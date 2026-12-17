"""`sdetkit mcp`: SDETKit as an MCP server, so a coding agent can check its own work.

It speaks the Model Context Protocol over stdio (one JSON-RPC 2.0 message per line). `TOOLS`
holds every tool and the `sdetkit` command it runs; `tool_list` is what `tools/list` serves.
An agent starts with three of them:

- ``attack`` runs ``sdetkit attack``, the front door: every check that applies to the project,
  one verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), the problems with their evidence, fix and
  verify command, and what was not tested. The tool returns the command's verdict as it is,
  and NOT_RUN when the command leaves no report it can trust.
- ``gate_fast`` runs ``sdetkit gate fast``: the repository's lint, format, types and tests, with
  one verdict and the first failure.
- ``verify_change`` runs ``sdetkit verify change`` on the agent's change: by default the
  uncommitted work in the repository, untracked files included, against HEAD. It answers
  VERIFIED, REVIEW, FAILED or NOT_RUN, with the findings (tests removed, emptied or skipped) and
  which of the change's tests fail without it; for FAILED, why each broken test fails.

A tool whose command is on the CLI's experimental list (`sdetkit.cli.EXPERIMENTAL`) is served
last, with a description that starts with "Experimental: " and is that command's own help line.
The list decides, each time the tools are listed: a command that graduates changes its tool
with no edit here. No tool and no tool name is removed or hidden.

The tools run the repository's own tests and tools, as the agent's own commands would.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

from sdetkit import cli, lanes
from sdetkit.verdict import NOT_RUN
from sdetkit.versioning import tool_version

JsonObject = dict[str, Any]

# Newest first. The tools use nothing that changed between these revisions.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "sdetkit"
DEFAULT_TIMEOUT_SECONDS = 1800

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_REPO_ROOT = {
    "type": "string",
    "description": "Repository to check (default: the server's working directory).",
}
_LANE = {"type": "string", "enum": list(lanes.LANE_IDS)}
# Every tool, and the `sdetkit` commands it runs ("commands", as typed after `sdetkit`).
# `tool_list` builds what `tools/list` serves from these: a tool with no "title" or
# "description" here is described by its command's own help line, a "note" says what the tool
# does with the command, and the CLI's experimental list marks the tools it covers.
TOOLS: list[JsonObject] = [
    {
        "name": "attack",
        "commands": ("attack",),
        "title": "Run every check that applies",
        # Its description, and the help of `lanes`, `skip_lanes` and `profile`, are read from
        # the command's own parser when the tool is listed (`_attack_definition`).
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": {
                    "type": "string",
                    "description": "The project to check (default: the server's working directory).",
                },
                "lanes": {"type": "array", "items": _LANE},
                "skip_lanes": {"type": "array", "items": _LANE},
                "profile": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "verify_change",
        "commands": ("verify change",),
        "title": "Verify a change",
        "description": (
            "Run the repository's tests before and after a change in a temporary clone and check "
            "that no test was removed, emptied, skipped or configured away. With no `head` or "
            "`patch`, it verifies the uncommitted work (untracked files included) against HEAD: "
            "call it before you commit or open a pull request. Answers VERIFIED, REVIEW, FAILED "
            "or NOT_RUN, the reasons, which of the change's tests fail without it and, for "
            "FAILED, why each broken test fails, and which changed lines of code no test runs. "
            "The repository's working tree is not modified."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "base": {
                    "type": "string",
                    "description": "Commit the change starts from (with `head` or `patch`).",
                },
                "head": {
                    "type": "string",
                    "description": "Commit or branch holding the change.",
                },
                "pr": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "A GitHub pull request to verify, by number: its head from "
                    "origin, from where it left the default branch (or from `base`).",
                },
                "patch": {
                    "type": "string",
                    "description": "Path of a unified diff to verify on top of `base`.",
                },
                "pytest_args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Arguments for the test runner, such as test paths.",
                },
                "project": {
                    "type": "string",
                    "description": "Folder of the repository whose tests run, in a repository "
                    "of several projects (web/ with its package.json, svc/ with its go.mod). "
                    "Default: every project the change touches, in one report.",
                },
                "runner": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "pytest",
                        "vitest",
                        "jest",
                        "node",
                        "go",
                        "maven",
                        "gradle",
                    ],
                    "description": "Test runner (default auto: pytest in a Python project, "
                    "otherwise the one package.json uses, otherwise go test with a go.mod, otherwise Maven or Gradle).",
                },
                "network": {
                    "type": "string",
                    "enum": ["allow", "deny"],
                    "description": "deny runs the tests with no network but their own loopback "
                    "(Linux network namespace); use it for code you do not trust yet.",
                },
                "min_changed_coverage": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "Percentage of the changed lines of code the tests must run "
                    "(pytest, go test, jest, vitest, node --test, Maven, Gradle); below it the status "
                    "is REVIEW. "
                    "Default 0: only reported.",
                },
                "mutate": {
                    "type": "boolean",
                    "description": "Also alter the changed lines the tests run, one operator or "
                    "constant at a time, and run the tests on each: a mutant every test passes "
                    "with is a changed line no test checks. Each mutant runs the tests again.",
                },
                "max_mutation_seconds": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "Start no further mutant after this many seconds (default: "
                    "no limit); the result says how many did not run.",
                },
                "max_mutants": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "At most this many mutants (default 20).",
                },
                "min_mutation_score": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "Percentage of the mutants the tests must catch; below it "
                    "the status is REVIEW. Setting it turns `mutate` on. Default 0: only reported.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "gate_fast",
        "commands": ("gate fast",),
        "title": "Run the fast quality gate",
        "description": (
            "Run the repository's own checks (ruff, mypy, pytest, and other test suites it "
            "configures) and return one verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), the first "
            "failure and the command to run next."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "only": {
                    "type": "string",
                    "description": "Comma-separated steps to run, for example `ruff,pytest`.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "doctor",
        "commands": ("doctor --checkup",),
        "title": "Run doctor's setup checkup",
        "description": (
            "Run the setup checkup of `sdetkit doctor`: environment, packaging and repository "
            "checks, not the project's tests, linter or type checker. It runs no project code. "
            "Each boolean argument adds checks. Returns whether every check passed, the score, "
            "the failed checks, the judgment, the recommendations and the next action."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "release": {
                    "type": "boolean",
                    "description": "Run release-specific metadata and clean-tree validation.",
                },
                "repo": {
                    "type": "boolean",
                    "description": "Validate gate scripts, templates, and pre-commit hooks.",
                },
                "ci": {
                    "type": "boolean",
                    "description": "Verify CI workflows and security governance files.",
                },
                "deps": {
                    "type": "boolean",
                    "description": "Validate dependency consistency.",
                },
                "ascii": {
                    "type": "boolean",
                    "description": "Verify pure ASCII source files under src/ and tools/.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "diagnose_failure",
        "commands": ("investigate failure",),
        "title": "Diagnose a failure log",
        "description": (
            "Classify a failure log (test output, a traceback or a CI log) with `sdetkit "
            "investigate failure`. Give `log_text` or `log_path`, not both. Returns the "
            "classification, a summary, the confidence, the proof commands to run and the "
            "next actions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "log_text": {
                    "type": "string",
                    "description": "Raw test failure text or traceback to diagnose.",
                },
                "log_path": {
                    "type": "string",
                    "description": "Path to a text log file to diagnose (alternative to `log_text`).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run_mutation",
        "commands": ("verify mutation",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a file or folder to mutate. If omitted, mutates working tree change."
                    ),
                },
                "pytest_args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Arguments for pytest, such as specific test file paths.",
                },
                "max_mutants": {
                    "type": "integer",
                    "description": "Maximum number of mutants to synthesize and test (1-200, default 20).",
                },
                "min_mutation_score": {
                    "type": "integer",
                    "description": "Required mutation score percentage (0-100, default 0).",
                },
                "max_mutation_seconds": {
                    "type": "number",
                    "description": "Maximum runtime budget in seconds for mutation testing.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "auto_fix",
        "commands": ("auto-fix",),
        "note": "It previews the fix unless `apply` is true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": {
                    "type": "string",
                    "description": "Root directory of the repository (default: current workspace).",
                },
                "log_text": {
                    "type": "string",
                    "description": "Raw error log or traceback text to diagnose and fix.",
                },
                "log_path": {
                    "type": "string",
                    "description": "Relative path to a saved failure log file.",
                },
                "apply": {
                    "type": "boolean",
                    "description": "Whether to apply the verified safe fix (default: false / dry-run preview).",
                },
                "rules": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Specific remediation rules to apply: 'all', 'format', 'imports', "
                        "'unused_imports', 'whitespace', 'lint'."
                    ),
                },
                "diff": {
                    "type": "boolean",
                    "description": "Whether to include unified diff of changes in output (default: false).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hunt_flakes",
        "commands": ("flake-hunter",),
        "title": "Hunt flaky tests",
        "description": (
            "Rerun the target tests with pytest (`runs` times, default 5) and report the tests "
            "that pass in some runs and fail in others. With `shuffle` (the default) each run "
            "gets another hash seed and another test order: run 1 as collected, run 2 reversed, "
            "the rest shuffled. Returns the verdict (deterministic, flaky, broken or not_run), "
            "the flaky tests, the flake rate and each run. When a run fails, a replay capsule "
            "is written under `.sdetkit/capsules/` in the repository."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target test file or test ID (e.g. tests/test_api.py::test_case).",
                },
                "runs": {
                    "type": "integer",
                    "description": "Number of test iterations to execute (2-100, default 5).",
                },
                "shuffle": {
                    "type": "boolean",
                    "description": "Whether to randomize hash seeds and execution order (default: true).",
                },
                "max_seconds": {
                    "type": "number",
                    "description": "Maximum total runtime budget in seconds for flake hunting.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "select_impacted_tests",
        "commands": ("test-impact",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific changed file paths to analyze (default: detects uncommitted git changes).",
                },
                "base": {
                    "type": "string",
                    "description": "Git base reference to diff against (e.g. main, HEAD~1).",
                },
                "run": {
                    "type": "boolean",
                    "description": "Whether to execute the selected impacted tests immediately (default: false).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "manage_test_quarantine",
        "commands": ("quarantine",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "action": {
                    "type": "string",
                    "enum": [
                        "add",
                        "list",
                        "audit",
                        "filter",
                        "shadow_run",
                        "graduate",
                    ],
                    "description": "Quarantine action: add, list, audit, filter, shadow_run, or graduate.",
                },
                "test_id": {
                    "type": "string",
                    "description": "Test ID (e.g. tests/test_api.py::test_case) for add or graduate actions.",
                },
                "reason": {
                    "type": "string",
                    "description": "Reason for quarantining the test.",
                },
                "ttl_days": {
                    "type": "integer",
                    "description": "Time-to-live in days before quarantine expires (default: 7).",
                },
                "owner": {
                    "type": "string",
                    "description": "Responsible engineer or team handle.",
                },
                "issue_url": {
                    "type": "string",
                    "description": "Tracking bug/issue URL.",
                },
                "classification": {
                    "type": "string",
                    "description": "Failure cause classification (e.g. TIMING_RACE, STATE_POLLUTION).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["k", "ignore"],
                    "description": "Pytest exclusion mode for filter action (default: k).",
                },
                "runs": {
                    "type": "integer",
                    "description": "Number of consecutive iterations required for graduation (default: 10).",
                },
                "manifest_path": {
                    "type": "string",
                    "description": "Custom path to quarantine manifest JSON.",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "evaluate_blast_radius",
        "commands": ("blast-radius",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific changed file paths to analyze (default: detects uncommitted git changes).",
                },
                "base": {
                    "type": "string",
                    "description": "Git base reference to diff against (e.g. main, HEAD~1).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "heal_workspace",
        "commands": ("auto-fix --verify",),
        "note": (
            "It previews the fix and the quarantine unless `apply` is true; with `apply` it "
            "also runs the tests the changed files affect, unless `verify` is false."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "apply": {
                    "type": "boolean",
                    "description": "Whether to apply verified fixes and quarantine (default: false / preview).",
                },
                "verify": {
                    "type": "boolean",
                    "description": "Whether to run impacted test verification post-heal (default: true).",
                },
                "target_test": {
                    "type": "string",
                    "description": "Optional test ID to evaluate for flakiness and auto-quarantine.",
                },
                "log_text": {
                    "type": "string",
                    "description": "Raw error log or traceback to diagnose and heal.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "inject_chaos",
        "commands": ("chaos",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target test ID, file, or path to execute under chaos (default: all tests).",
                },
                "profile": {
                    "type": "string",
                    "enum": [
                        "combined",
                        "latency",
                        "race",
                        "memory",
                        "transient_error",
                    ],
                    "description": "Chaos injection profile preset (default: combined).",
                },
                "latency_ms": {
                    "type": "integer",
                    "description": "Latency delay in milliseconds injected into sleep and socket ops (default: 50).",
                },
                "jitter_ms": {
                    "type": "integer",
                    "description": "Variance in milliseconds applied to latency (default: 25).",
                },
                "switch_interval_us": {
                    "type": "integer",
                    "description": "Thread switch interval in microseconds to force thread interleaving (default: 10).",
                },
                "memory_mb": {
                    "type": "integer",
                    "description": "Synthetic memory buffer overhead in megabytes (default: 0).",
                },
                "fault_rate": {
                    "type": "number",
                    "description": "Transient fault injection rate between 0.0 and 1.0 (default: 0.0).",
                },
                "runs": {
                    "type": "integer",
                    "description": "Number of chaos iterations to execute (default: 3).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shard_test_suite",
        "commands": ("shard",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "nodes": {
                    "type": "integer",
                    "description": "Total number of parallel worker nodes (default: 4).",
                },
                "index": {
                    "type": "integer",
                    "description": "Target worker node index to allocate and query (0 to nodes-1, default: 0).",
                },
                "use_cache": {
                    "type": "boolean",
                    "description": "Whether to enable AST subtree caching to skip unimpacted tests (default: false).",
                },
                "test_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional explicit subset of test files to partition.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_reliability_trends",
        "commands": ("trend",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "days": {
                    "type": "integer",
                    "description": "Lookback window in days (default: 30).",
                },
                "metric": {
                    "type": "string",
                    "enum": ["all", "health", "mutation", "quarantine", "rvi"],
                    "description": "Specific metric trajectory to isolate (default: all).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "classify_flake_risk",
        "commands": ("genome",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target test file or directory path to audit (default: tests/).",
                },
                "max_risk": {
                    "type": "integer",
                    "description": "Maximum allowable flake risk score before flagging error (default: 50).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run_polyglot_tests",
        "commands": ("polyglot",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target project directory or test path to run (default: discover from root).",
                },
                "languages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of languages to filter (e.g. ['python', 'go', 'javascript', 'java']).",
                },
                "fail_fast": {
                    "type": "boolean",
                    "description": "Stop execution upon first failing project (default: false).",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds per runner (default: 120).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "profile_performance_regression",
        "commands": ("perf",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target test file, folder, or benchmark script (default: tests/).",
                },
                "iterations": {
                    "type": "integer",
                    "description": "Number of benchmark iterations to run (default: 3).",
                },
                "baseline": {
                    "type": "string",
                    "description": "Optional path to golden performance baseline JSON report.",
                },
                "max_regression_percent": {
                    "type": "number",
                    "description": "Maximum allowable P50 latency increase percentage before error (default: 15.0).",
                },
                "save_baseline": {
                    "type": "string",
                    "description": "Optional path to save current profile as new golden baseline.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds per iteration (default: 60).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "audit_supply_chain_provenance",
        "commands": ("provenance",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "policy": {
                    "type": "string",
                    "enum": ["permissive", "allow-copyleft"],
                    "description": "License policy enforcement level (default: permissive).",
                },
                "allow_unpinned": {
                    "type": "boolean",
                    "description": "Allow unpinned dependencies without raising warnings (default: false).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "extract_agent_context",
        "commands": ("context",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "log": {
                    "type": "string",
                    "description": "Raw test output or failure traceback text.",
                },
                "log_file": {
                    "type": "string",
                    "description": "Optional path to failure log file.",
                },
                "max_tokens": {
                    "type": "integer",
                    "description": "Maximum token budget for prompt payload (default: 1500).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "generate_release_dossier",
        "commands": ("release-room",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "title": {
                    "type": "string",
                    "description": "Custom title for executive release dossier (default: SDETKit Executive Release Dossier).",
                },
                "format": {
                    "type": "string",
                    "enum": ["html", "json", "md", "text"],
                    "description": "Output report format (default: md).",
                },
                "step_summary": {
                    "type": "boolean",
                    "description": "Whether to append Markdown summary to GITHUB_STEP_SUMMARY (default: false).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bisect_flaky_test",
        "commands": ("bisect",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Target test id or path (e.g. tests/test_api.py::test_case).",
                },
                "good_ref": {
                    "type": "string",
                    "description": "Known good git commit or reference (optional).",
                },
                "bad_ref": {
                    "type": "string",
                    "description": "Known bad git commit or reference (default: HEAD).",
                },
                "runs": {
                    "type": "integer",
                    "description": "Number of test iterations to execute per commit sample (default: 3).",
                },
                "max_commits": {
                    "type": "integer",
                    "description": "Maximum number of commits in range to search (default: 15).",
                },
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "evaluate_reliability_slo",
        "commands": ("slo",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "runs_path": {
                    "type": "string",
                    "description": "Optional path to a test runs JSON file or directory.",
                },
                "policy_path": {
                    "type": "string",
                    "description": "Optional path to a custom SLO policy JSON file.",
                },
                "max_flakiness_percent": {
                    "type": "number",
                    "description": "Maximum allowed pipeline flakiness rate in percent (e.g. 2.0).",
                },
                "max_p95_latency_seconds": {
                    "type": "number",
                    "description": "Maximum allowed P95 CI pipeline latency in seconds (e.g. 1200.0).",
                },
                "min_change_coverage_percent": {
                    "type": "number",
                    "description": "Minimum required changed line coverage percent (e.g. 85.0).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cluster_failure_signatures",
        "commands": ("cluster",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "input_path": {
                    "type": "string",
                    "description": "Optional path to a failed CI log, JSON failure report, or directory.",
                },
                "min_similarity": {
                    "type": "number",
                    "description": "Similarity threshold (0.0 to 1.0) for clustering (default: 0.65).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run_shadow_qualification",
        "commands": ("shadow",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Optional target test file or selector (e.g. tests/test_api.py).",
                },
                "profiles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of shadow profile names to evaluate (default: baseline, prod_strict, ci_isolated).",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Maximum execution timeout in seconds per profile (default: 30.0).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "evaluate_release_ship_gate",
        "commands": ("ship",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "tier": {
                    "type": "string",
                    "enum": ["auto", "1", "2", "3"],
                    "description": "Verification tier (default: auto, dynamically computed from blast radius).",
                },
                "blast_radius": {
                    "type": "number",
                    "description": "Optional manual blast radius override score (0.0 to 100.0).",
                },
                "offline_strict": {
                    "type": "boolean",
                    "description": "Whether to audit outbound network traffic during the run: connections and DNS lookups that leave the machine are blocked and recorded in the gate's own Python process (default: false).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_ci_cache_and_finops",
        "commands": ("trend --finops", "shard --cache"),
        "note": (
            "`action` runs `sdetkit trend --finops` (`finops_ledger`, the default) or "
            "`sdetkit shard --cache` (`inspect_cache`, `shard_status`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "action": {
                    "type": "string",
                    "enum": ["finops_ledger", "inspect_cache", "shard_status"],
                    "description": "Query action to perform: finops_ledger (default), inspect_cache, or shard_status.",
                },
                "ci_runner_cost_per_minute": {
                    "type": "number",
                    "description": "CI runner compute cost per minute in USD (default: 0.008).",
                },
                "engineer_hourly_rate": {
                    "type": "number",
                    "description": "Engineer hourly productivity rate in USD (default: 75.0).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "advise_operational_remediation",
        "commands": ("advise",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "target": {
                    "type": "string",
                    "description": "Optional target test file or directory to diagnose (e.g. tests/test_api.py).",
                },
                "log": {
                    "type": "string",
                    "description": "Raw failure output, traceback, or log content to diagnose.",
                },
                "log_path": {
                    "type": "string",
                    "description": "Optional path to a test failure or CI log file.",
                },
                "blast_radius": {
                    "type": "number",
                    "description": "Optional manual blast radius override score (0.0 to 100.0).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "replay_test_capsule",
        "commands": ("replay",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "capsule_path": {
                    "type": "string",
                    "description": "Path to the replay capsule JSON file (e.g. .sdetkit/capsules/cap_001.json).",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Execution timeout in seconds (default: 60).",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "required": ["capsule_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "audit_test_suite_bloat",
        "commands": ("prune",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of test directories or files to audit (default: ['tests']).",
                },
                "min_duration": {
                    "type": "number",
                    "description": "Minimum execution duration in seconds to consider for sloth test detection (default: 1.0).",
                },
                "max_bloat_score": {
                    "type": "number",
                    "description": "Maximum allowable bloat score (0-100) before flagging an error gate.",
                },
                "strict": {
                    "type": "boolean",
                    "description": "When true, report error if any zero-assertion test or zombie fixture is detected.",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "audit_mock_purity",
        "commands": ("verify-mocks",),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_root": _REPO_ROOT,
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of test directories or files to audit (default: ['tests']).",
                },
                "min_score": {
                    "type": "number",
                    "description": "Minimum allowable mock purity score (0-100) before flagging an error gate.",
                },
                "strict": {
                    "type": "boolean",
                    "description": "When true, report error if any mock purity smell is detected.",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json", "md"],
                    "description": "Output representation format (default: md).",
                },
            },
            "additionalProperties": False,
        },
    },
]

EXPERIMENTAL_PREFIX = "Experimental: "
# The tools an agent starts with, in the order the instructions name them.
_START_WITH = ("attack", "gate_fast", "verify_change")
_ATTACK_RETURNS = (
    "Returns the verdict, the problems with the blockers first (each with its evidence, its fix "
    "and the command that verifies it), every lane that could not run and why, and the "
    "surviving mutants (bugs the tests would not catch). It runs the project's own tests and "
    "tools. REVIEW and NOT_RUN are not a pass."
)


def is_experimental(command: str) -> bool:
    """Whether `sdetkit <command>` runs with the CLI's experimental stamp.

    The CLI's own lists decide, read when asked and the way `sdetkit.cli` reads them when it
    runs a command. Nothing in this module names an experimental command, so one that
    graduates changes its tool with no edit here.
    """

    name, *rest = command.split()
    pair = f"{name} {rest[0]}" if rest else name
    if name in cli.EXPERIMENTAL and pair not in cli.EXPERIMENTAL_PROVEN:
        return True
    return name in cli.SUBCOMMANDS and pair in cli.EXPERIMENTAL


def _command_help(command: str) -> str:
    """The command's own help line: what `sdetkit --help`, or its group's help, says of it."""

    name, *rest = command.split()
    table = cli.SUBCOMMANDS.get(name, {})
    if rest and rest[0] in table:
        return table[rest[0]][1]
    return cli.COMMANDS[name].help


def _definition(name: str) -> JsonObject:
    return next(tool for tool in TOOLS if tool["name"] == name)


def _experimental(definition: Mapping[str, Any]) -> bool:
    return any(is_experimental(command) for command in definition["commands"])


def _attack_definition(definition: Mapping[str, Any]) -> JsonObject:
    """`attack`, with its description and its options' help read from the command's parser."""

    from sdetkit.front_door import attack

    parser = attack._parser()
    helps = {action.dest: str(action.help) for action in parser._actions}
    schema = definition["inputSchema"]
    properties = dict(schema["properties"])
    for argument, option in (
        ("lanes", "lane"),
        ("skip_lanes", "skip_lane"),
        ("profile", "profile"),
    ):
        properties[argument] = {**properties[argument], "description": helps[option]}
    properties["profile"]["enum"] = list(attack.PROFILES)
    return {
        **definition,
        "description": f"{parser.description} {_ATTACK_RETURNS}",
        "inputSchema": {**schema, "properties": properties},
    }


def tool_list() -> list[JsonObject]:
    """The tools as `tools/list` serves them: every tool, the experimental ones marked and last.

    A tool is experimental when a command it runs is (`is_experimental`): its description then
    starts with "Experimental: " and its title ends with " (experimental)". A tool with no
    description of its own is described by its command's help line, and one with no title is
    shown by its name.
    """

    proven: list[JsonObject] = []
    experimental: list[JsonObject] = []
    for definition in TOOLS:
        if definition["name"] == "attack":
            definition = _attack_definition(definition)
        name = str(definition["name"])
        marked = _experimental(definition)
        title = str(definition.get("title") or name)
        description = str(
            definition.get("description")
            or "; ".join(_command_help(command) for command in definition["commands"]) + "."
        )
        if definition.get("note"):
            description = f"{description} {definition['note']}"
        (experimental if marked else proven).append(
            {
                "name": name,
                "title": f"{title} (experimental)" if marked else title,
                "description": (EXPERIMENTAL_PREFIX if marked else "") + description,
                "inputSchema": definition["inputSchema"],
            }
        )
    return proven + experimental


def _names() -> tuple[list[str], list[str]]:
    """The tools' names: those that are not experimental, then the experimental ones."""

    experimental = [str(tool["name"]) for tool in TOOLS if _experimental(tool)]
    proven = [str(tool["name"]) for tool in TOOLS if str(tool["name"]) not in experimental]
    return proven, experimental


def instructions() -> str:
    """What the server tells an agent at `initialize`: where to start, what is experimental."""

    proven, experimental = _names()
    others = [name for name in proven if name not in _START_WITH]
    text = (
        "Start with attack: it runs every check that applies to the project and returns one "
        "verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), the problems it found, each with its "
        "evidence, fix and verify command, and what it could not test. While you work, call "
        "gate_fast to run the project's own lint, format, types and tests. Before you commit "
        "or open a pull request, call verify_change: it checks that your change passes the "
        "repository's tests without weakening them. Only SHIP (VERIFIED from verify_change) is "
        "a pass: REVIEW needs a person to look, and NOT_RUN means nothing was proven. When a "
        "tool answers NO_SHIP or FAILED, its output says why each check failed."
    )
    if others:
        text += f" The other tools that are not experimental: {', '.join(others)}."
    if experimental:
        text += (
            f' Experimental tools (their descriptions start with "{EXPERIMENTAL_PREFIX.strip()}") '
            "run commands that are not yet proven against planted defects; their output and "
            "options may change, so do not read their answers as a verdict: "
            f"{', '.join(experimental)}."
        )
    return text


class ToolError(ValueError):
    """Arguments a tool cannot run with."""


def _bool_arg(arguments: Mapping[str, Any], name: str, default: bool) -> bool:
    """Read a boolean argument; anything but true, false or absent is an error.

    `bool("false")` is True, so a string must never be read as a boolean.
    """
    value = arguments.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ToolError(f"{name} must be a boolean")
    return value


def _int_arg(arguments: Mapping[str, Any], name: str, default: int, *, minimum: int = 1) -> int:
    """Read a whole-number argument of at least `minimum`, or the default when absent."""
    value = arguments.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ToolError(f"{name} must be an integer of at least {minimum}")
    return value


def _sdetkit(args: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sdetkit", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        shell=False,
    )


def _repo_root(arguments: Mapping[str, Any], cwd: Path) -> Path:
    root = (cwd / str(arguments.get("repo_root") or ".")).resolve()
    if not root.is_dir():
        raise ToolError(f"repo_root is not a directory: {root}")
    return root


def _strings(arguments: Mapping[str, Any], key: str) -> list[str]:
    value = arguments.get(key) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ToolError(f"{key} must be a list of strings")
    return value


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _percent(value: Any, name: str = "min_changed_coverage") -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        raise ToolError(f"{name} must be a number from 0 to 100")
    return float(value)


def _mutation_args(arguments: Mapping[str, Any]) -> list[str]:
    mutate = arguments.get("mutate")
    if mutate is not None and not isinstance(mutate, bool):
        raise ToolError("mutate must be true or false")
    limit = arguments.get("max_mutants")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200
    ):
        raise ToolError("max_mutants must be a whole number from 1 to 200")
    score = _percent(arguments.get("min_mutation_score"), "min_mutation_score")
    seconds = arguments.get("max_mutation_seconds")
    if seconds is not None and (
        isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0
    ):
        raise ToolError("max_mutation_seconds must be a number above 0")
    return [
        *(["--mutate"] if mutate else []),
        *(["--max-mutants", str(limit)] if limit is not None else []),
        *(["--max-mutation-seconds", str(seconds)] if seconds is not None else []),
        *(["--min-mutation-score", str(score)] if score else []),
    ]


def _mutation(mutation: Mapping[str, Any] | None) -> JsonObject | None:
    """The mutants an agent acts on: the score, and the changed lines no test checks."""

    if not mutation:
        return None
    return {
        "ran": bool(mutation.get("ran")),
        "score": mutation.get("score"),
        "survived": [
            {key: item.get(key, "") for key in ("path", "line", "before", "after", "hint")}
            for item in mutation.get("mutants", [])
            if item["outcome"] == "survived"
        ],
        "reason": mutation.get("reason", ""),
    }


def _changed_lines(coverage: Mapping[str, Any]) -> JsonObject:
    """The changed-line coverage an agent acts on: the share, and the lines no test runs."""

    return {
        "measured": bool(coverage.get("measured")),
        "percent": coverage.get("percent"),
        "not_run": {
            item["path"]: item["not_run"] for item in coverage.get("files", []) if item["not_run"]
        },
        "reason": coverage.get("reason", ""),
    }


_FINDING_KEYS = ("severity", "location", "message", "evidence", "fix", "verify", "rule_id")
_LANE_KEYS = ("lane", "status", "not_run_reason", "setup_command", "evidence_dir")


def _lane_ids(arguments: Mapping[str, Any], key: str) -> list[str]:
    chosen = _strings(arguments, key)
    unknown = [lane_id for lane_id in chosen if lane_id not in lanes.LANE_IDS]
    if unknown:
        raise ToolError(
            f"unknown lane(s) {', '.join(unknown)}; choose from {', '.join(lanes.LANE_IDS)}"
        )
    return chosen


def _attack_record(report: Mapping[str, Any]) -> JsonObject:
    """The front door's report as an agent acts on it: every value is the report's own."""

    records = [record for record in report.get("lanes") or [] if isinstance(record, Mapping)]
    rank = {severity: index for index, severity in enumerate(lanes.SEVERITIES)}
    findings = [
        {"lane": record.get("lane"), **{key: finding.get(key) for key in _FINDING_KEYS}}
        for record in records
        for finding in record.get("findings") or []
        if isinstance(finding, Mapping)
    ]
    # Blockers first; within a severity, the lanes' own order.
    findings.sort(key=lambda item: rank.get(str(item["severity"]), len(rank)))
    return {
        "verdict": report.get("decision"),
        "reasons": report.get("reasons", []),
        "next_action": report.get("next_action", ""),
        "findings": findings,
        "not_tested": report.get("not_tested", []),
        "surviving_mutants": report.get("surviving_mutants", []),
        "lanes": [{key: record.get(key) for key in _LANE_KEYS} for record in records],
        "not_applicable": report.get("not_applicable", []),
        "skipped": report.get("skipped", []),
        "profile": report.get("profile", ""),
    }


_ATTACK_BY_HAND = (
    "Run `python -m sdetkit attack` in the project to see what stopped it, then call attack again."
)


def _attack_not_run(reason: str, next_action: str = _ATTACK_BY_HAND) -> JsonObject:
    """No report to act on: nothing was proven, and the call is an error."""

    report = {"decision": NOT_RUN, "reasons": [reason], "next_action": next_action}
    return {"text": reason, "structured": _attack_record(report), "error": True}


def attack_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    # A misspelt argument (`profiles`, `skip_lane`) would run another attack than the one asked
    # for, and its verdict would be read as the answer.
    takes = list(_definition("attack")["inputSchema"]["properties"])
    unknown = sorted(str(argument) for argument in arguments if argument not in takes)
    if unknown:
        raise ToolError(
            f"unknown argument(s) {', '.join(unknown)}; attack takes {', '.join(takes)}"
        )
    root = _repo_root(arguments, cwd)
    only = _lane_ids(arguments, "lanes")
    skip = _lane_ids(arguments, "skip_lanes")
    from sdetkit.front_door.attack import EXIT_CODES, PROFILES, render_markdown

    profile = arguments.get("profile")
    if profile is not None and profile not in PROFILES:
        raise ToolError(f"profile must be one of: {', '.join(PROFILES)}")
    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        report_path = Path(temp_dir) / "attack.json"
        args = [
            "attack",
            "--root",
            str(root),
            "--format",
            "json",
            "--out",
            str(report_path),
            *(["--profile", str(profile)] if profile is not None else []),
            *(part for lane_id in only for part in ("--lane", lane_id)),
            *(part for lane_id in skip for part in ("--skip-lane", lane_id)),
        ]
        try:
            completed = _sdetkit(args, cwd=root, timeout=timeout)
        except subprocess.TimeoutExpired:
            return _attack_not_run(
                f"sdetkit attack did not finish in {timeout} seconds",
                "Run fewer lanes (`lanes`, `skip_lanes`), or start the server with a larger "
                "--timeout-seconds.",
            )
        try:
            report = json.loads(_read(report_path) or "null")
        except ValueError:
            report = None
    code = completed.returncode
    if not isinstance(report, dict) or not report.get("decision"):
        return _attack_not_run(
            completed.stderr.strip() or f"sdetkit attack exited with {code} and wrote no verdict"
        )
    if EXIT_CODES.get(str(report["decision"])) != code:
        # The command says its verdict twice, in the report and in the exit code. A report the
        # exit code contradicts, or one whose decision is no verdict, is never passed on.
        return _attack_not_run(
            f"sdetkit attack exited with {code}, which is not the exit code of the verdict in "
            "its report: nothing was proven"
        )
    return {"text": render_markdown(report), "structured": _attack_record(report), "error": False}


def verify_change_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    head, patch, base = (str(arguments.get(key) or "") for key in ("head", "patch", "base"))
    pr = arguments.get("pr")
    if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr < 1):
        raise ToolError("pr must be a pull request number")
    if sum(bool(value) for value in (head, patch, pr)) > 1:
        raise ToolError("give one of `head`, `patch` or `pr`")
    if base and not (head or patch or pr):
        raise ToolError(
            "`base` needs `head`, `patch` or `pr`; without them the uncommitted work is used"
        )
    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        source = (
            ["--head", head]
            if head
            else (["--patch", patch] if patch else ["--pr", str(pr)] if pr else ["--working-tree"])
        )
        args = [
            "verify",
            "change",
            *source,
            *(["--base", base] if base else []),
            "--runner",
            str(arguments.get("runner") or "auto"),
            *(["--project", str(arguments["project"])] if arguments.get("project") else []),
            "--network",
            str(arguments.get("network") or "allow"),
            "--min-changed-coverage",
            str(_percent(arguments.get("min_changed_coverage"))),
            *_mutation_args(arguments),
            "--repo-root",
            str(root),
            "--out-dir",
            str(out / "report"),
            "--summary-out",
            str(out / "summary.md"),
            "--format",
            "json",
            "--",
            *_strings(arguments, "pytest_args"),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        summary = _read(out / "summary.md").strip()
        try:
            report = json.loads(completed.stdout)
        except ValueError:
            report = {}
    status = str(report.get("status") or "NOT_RUN")
    text = summary or completed.stderr.strip() or f"sdetkit exited with {completed.returncode}"
    return {
        "text": text,
        "structured": {
            "status": status,
            "verdict": (report.get("verdict") or {}).get("decision", "NOT_RUN"),
            "reasons": report.get("reasons", [completed.stderr.strip()] if not report else []),
            "next_action": report.get("next_action", ""),
            "projects": [
                {key: item.get(key) for key in ("project", "runner", "status", "reasons")}
                for item in report.get("projects") or []
            ],
            "proving_tests": ((report.get("tests") or {}).get("proof") or {}).get("proving", []),
            "findings": [finding.get("code") for finding in report.get("findings", [])],
            "failures": (report.get("tests") or {}).get("failures", {}),
            "changed_lines": _changed_lines(report.get("changed_coverage") or {}),
            "mutation": _mutation(report.get("mutation")),
        },
        "error": not report,
    }


def gate_fast_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    only = str(arguments.get("only") or "")
    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        args = [
            "gate",
            "fast",
            "--root",
            str(root),
            "--format",
            "json",
            "--out",
            str(out / "gate-fast.json"),
            "--summary-out",
            str(out / "summary.md"),
            *(["--only", only] if only else []),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        summary = _read(out / "summary.md").strip()
        try:
            payload = json.loads(_read(out / "gate-fast.json") or "{}")
        except ValueError:
            payload = {}
    verdict = payload.get("verdict") or {}
    text = summary or completed.stderr.strip() or f"sdetkit exited with {completed.returncode}"
    return {
        "text": text,
        "structured": {
            "verdict": verdict.get("decision", "NOT_RUN"),
            "reasons": verdict.get("reasons", []),
            "next_action": payload.get("next_action", {}),
            "failed_steps": payload.get("failed_steps", []),
        },
        "error": not payload,
    }


def doctor_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    for flag in ("release", "repo", "ci", "deps", "ascii"):
        val = arguments.get(flag)
        if val is not None and not isinstance(val, bool):
            raise ToolError(f"{flag} must be true or false")
    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "doctor.json"
        args = [
            "doctor",
            # The setup checkup: the MCP tool returns in seconds and runs no project code.
            "--checkup",
            "--format",
            "json",
            "--out",
            str(json_out),
            *(["--release"] if arguments.get("release") else []),
            *(["--repo"] if arguments.get("repo") else []),
            *(["--ci"] if arguments.get("ci") else []),
            *(["--deps"] if arguments.get("deps") else []),
            *(["--ascii"] if arguments.get("ascii") else []),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
    ok = bool(payload.get("ok"))
    score = payload.get("score")
    judgment = payload.get("judgment") or {}
    next_action = payload.get("next_action") or {}
    failed_checks = (payload.get("quality") or {}).get("failed_check_ids", [])
    status_label = "PASS" if ok else "FAIL"
    # No check ran: the score is null, so say so instead of printing None%.
    score_text = f"{score}%" if isinstance(score, int) else "not measured"
    quality = payload.get("quality") or {}
    ran = int(quality.get("passed_checks", 0) or 0) + int(quality.get("failed_checks", 0) or 0)
    selected = int(quality.get("selected_checks", 0) or 0)
    text = (
        f"### SDETKit doctor: {status_label} (score: {score_text}, {ran} of {selected} checks ran)\n\n"
        f"**Judgment**: {judgment.get('summary', 'No summary')}\n"
        f"**Next move**: {(judgment.get('top_judgment') or {}).get('next_move', 'No immediate action required.')}\n"
    )
    if failed_checks:
        text += f"\n**Failed checks**: {', '.join(failed_checks)}\n"
    if next_action.get("next_command"):
        text += f"**Next command**: `{next_action['next_command']}`\n"
    if completed.stderr.strip():
        text += f"\n```\n{completed.stderr.strip()}\n```"
    return {
        "text": text.strip(),
        "structured": {
            "ok": ok,
            "score": score,
            "failed_checks": failed_checks,
            "judgment": {
                "status": judgment.get("status", ""),
                "severity": judgment.get("severity", ""),
                "summary": judgment.get("summary", ""),
                "next_move": (judgment.get("top_judgment") or {}).get("next_move", ""),
            },
            "recommendations": payload.get("recommendations", []),
            "next_action": next_action,
        },
        "error": not ok,
    }


def diagnose_failure_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    log_text = arguments.get("log_text")
    log_path = arguments.get("log_path")
    if bool(log_text) == bool(log_path):
        raise ToolError("give exactly one of `log_text` or `log_path`")
    if log_text is not None and not isinstance(log_text, str):
        raise ToolError("log_text must be a string")
    if log_path is not None and not isinstance(log_path, str):
        raise ToolError("log_path must be a string")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        if log_text is not None:
            target_log = out / "failure.log"
            target_log.write_text(log_text, encoding="utf-8")
        else:
            target_log = (root / str(log_path)).resolve()
            if not target_log.is_file():
                raise ToolError(f"log_path does not exist: {target_log}")

        args = [
            "investigate",
            "failure",
            "--log",
            str(target_log),
            "--format",
            "json",
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(completed.stdout or "{}")
        except ValueError:
            payload = {}

    ok = bool(payload.get("ok", True)) and bool(payload)
    classification = payload.get("classification") or "UNKNOWN_FAILURE"
    summary = payload.get("summary") or "Failure analysis unavailable"
    confidence = payload.get("confidence") or "medium"
    proof_commands = payload.get("proof_commands") or []
    next_actions = payload.get("next_actions") or []
    safe_to_auto_fix = bool(payload.get("safe_to_auto_fix"))

    text = (
        f"### SDETKit failure diagnosis: {classification}\n\n"
        f"**Summary**: {summary}\n"
        f"**Confidence**: {confidence} | **Safe to auto-fix**: {safe_to_auto_fix}\n"
    )
    if proof_commands:
        cmds = "\n".join(f"- `{cmd}`" for cmd in proof_commands)
        text += f"\n**Proof commands**:\n{cmds}\n"
    if next_actions:
        actions = "\n".join(f"- {action}" for action in next_actions)
        text += f"\n**Next actions**:\n{actions}\n"
    if completed.stderr.strip():
        text += f"\n```\n{completed.stderr.strip()}\n```"

    return {
        "text": text.strip(),
        "structured": payload,
        "error": not ok,
    }


def run_mutation_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_path = arguments.get("path")
    if target_path is not None and not isinstance(target_path, str):
        raise ToolError("path must be a string")
    limit = arguments.get("max_mutants")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200
    ):
        raise ToolError("max_mutants must be a whole number from 1 to 200")
    score = _percent(arguments.get("min_mutation_score"), "min_mutation_score")
    seconds = arguments.get("max_mutation_seconds")
    if seconds is not None and (
        isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0
    ):
        raise ToolError("max_mutation_seconds must be a number above 0")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "mutation.json"
        args = [
            "verify",
            "mutation",
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            *(["--path", str(target_path)] if target_path else []),
            *(["--max-mutants", str(limit)] if limit is not None else []),
            *(["--min-mutation-score", str(score)] if score else []),
            *(["--max-mutation-seconds", str(seconds)] if seconds is not None else []),
            "--",
            *_strings(arguments, "pytest_args"),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}

    ok = bool(payload.get("ok", True)) and bool(payload)
    from sdetkit.mutation_cli import render_markdown

    text = render_markdown(payload) if payload else completed.stderr.strip()
    return {
        "text": text.strip() or f"sdetkit exited with {completed.returncode}",
        "structured": payload,
        "error": not ok,
    }


def auto_fix_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    log_text = arguments.get("log_text")
    log_path = arguments.get("log_path")
    apply_val = arguments.get("apply")
    if apply_val is not None and not isinstance(apply_val, bool):
        raise ToolError("apply must be a boolean")
    apply_fix = bool(apply_val)

    rules_val = arguments.get("rules")
    if rules_val is not None:
        if isinstance(rules_val, list):
            if not all(isinstance(r, str) for r in rules_val):
                raise ToolError("rules must be an array of strings")
            rules_str = ",".join(rules_val)
        elif isinstance(rules_val, str):
            rules_str = rules_val
        else:
            raise ToolError("rules must be an array of strings or comma-separated string")
        from sdetkit.auto_fix import SUPPORTED_RULES, unknown_rules

        unknown = unknown_rules([r for r in rules_str.split(",") if r.strip()])
        if unknown:
            raise ToolError(
                f"unknown rule(s): {', '.join(unknown)}; choose from: {', '.join(SUPPORTED_RULES)}"
            )
    else:
        rules_str = None

    diff_val = arguments.get("diff")
    if diff_val is not None and not isinstance(diff_val, bool):
        raise ToolError("diff must be a boolean")
    include_diff = bool(diff_val)

    if log_text is not None and not isinstance(log_text, str):
        raise ToolError("log_text must be a string")
    if log_path is not None and not isinstance(log_path, str):
        raise ToolError("log_path must be a string")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "auto-fix.json"
        args = [
            "auto-fix",
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            *(["--apply"] if apply_fix else ["--dry-run"]),
        ]
        if rules_str:
            args.extend(["--rules", rules_str])
        if include_diff:
            args.append("--diff")
        if log_text is not None:
            target_log = out / "failure.log"
            target_log.write_text(log_text, encoding="utf-8")
            args.extend(["--log", str(target_log)])
        elif log_path is not None:
            target_log = (root / str(log_path)).resolve()
            if not target_log.is_file():
                raise ToolError(f"log_path does not exist: {target_log}")
            args.extend(["--log", str(target_log)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}

    ok = bool(payload.get("ok", True)) and bool(payload)
    from sdetkit.auto_fix import render_markdown as render_auto_fix_markdown

    text = (
        render_auto_fix_markdown(payload, dry_run=not apply_fix)
        if payload
        else completed.stderr.strip()
    )
    return {
        "text": text.strip() or f"sdetkit exited with {completed.returncode}",
        "structured": payload,
        "error": not ok,
    }


def hunt_flakes_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target = arguments.get("target")
    runs = arguments.get("runs")
    if runs is not None:
        if not isinstance(runs, int) or runs < 2 or runs > 100:
            raise ToolError("runs must be an integer between 2 and 100")
    else:
        runs = 5
    shuffle = _bool_arg(arguments, "shuffle", True)
    max_seconds = arguments.get("max_seconds")
    if max_seconds is not None and not isinstance(max_seconds, (int, float)):
        raise ToolError("max_seconds must be a number above 0")

    from sdetkit.flake_hunter import hunt_flakes, render_markdown

    payload = hunt_flakes(
        root=root,
        target=str(target) if target else None,
        runs=runs,
        shuffle=shuffle,
        timeout=timeout,
        max_seconds=float(max_seconds) if max_seconds is not None else None,
    )
    md = render_markdown(payload)
    return {
        "text": md,
        "structured": payload,
        "error": not payload.get("ok", True),
    }


def select_impacted_tests_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    files_val = arguments.get("files")
    if files_val is not None:
        if not isinstance(files_val, list) or not all(isinstance(f, str) for f in files_val):
            raise ToolError("files must be an array of strings")
        files = files_val
    else:
        files = None

    base_val = arguments.get("base")
    if base_val is not None and not isinstance(base_val, str):
        raise ToolError("base must be a string")
    base = base_val

    run_val = arguments.get("run")
    if run_val is not None and not isinstance(run_val, bool):
        raise ToolError("run must be a boolean")
    should_run = bool(run_val)

    from sdetkit.dependency_map import (
        analyze_impact,
        render_markdown,
        run_impacted_tests,
    )

    report = analyze_impact(root, files=files, base=base)
    exec_res = None
    if should_run and report.get("all_impacted_tests"):
        exec_res = run_impacted_tests(report, root=root, timeout=timeout)

    md = render_markdown(report, exec_res)
    payload = {**report, "execution": exec_res} if exec_res else report
    error = bool(exec_res and not exec_res.get("ok"))
    return {
        "text": md,
        "structured": payload,
        "error": error,
    }


def manage_test_quarantine_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    action = str(arguments.get("action") or "").lower().strip()
    if action not in {
        "add",
        "list",
        "audit",
        "filter",
        "shadow_run",
        "shadow-run",
        "graduate",
    }:
        raise ToolError("action must be one of: add, list, audit, filter, shadow_run, graduate")

    from sdetkit.flake_hunter import (
        add_to_quarantine,
        audit_quarantine,
        filter_quarantine,
        graduate_test,
        list_quarantine,
        render_quarantine_audit_markdown,
        render_quarantine_list_markdown,
        shadow_run_quarantine,
    )

    manifest_path = arguments.get("manifest_path")
    if manifest_path is not None and not isinstance(manifest_path, str):
        raise ToolError("manifest_path must be a string")

    if action == "add":
        test_id = str(arguments.get("test_id") or "").strip()
        if not test_id:
            raise ToolError("test_id is required for add action")
        reason = str(arguments.get("reason") or "")
        ttl_days = _int_arg(arguments, "ttl_days", 7)
        owner = str(arguments.get("owner") or "")
        issue_url = str(arguments.get("issue_url") or "")
        classification = str(arguments.get("classification") or "UNKNOWN")
        res = add_to_quarantine(
            root,
            test_id,
            reason=reason,
            ttl_days=ttl_days,
            owner=owner,
            issue_url=issue_url,
            classification=classification,
            manifest_path=manifest_path,
        )
        md = (
            f"### Quarantined Test Added\n\n"
            f"- **Test:** `{test_id}`\n"
            f"- **TTL:** `{ttl_days}d` (Expires: `{res['expires_at']}`)\n"
            f"- **Owner:** `{owner or 'unassigned'}`\n"
            f"- **File Exists:** `{res['file_exists']}`"
        )
        return {"text": md, "structured": res, "error": False}

    if action == "list":
        status_filter = arguments.get("status")
        res = list_quarantine(
            root,
            manifest_path=manifest_path,
            status_filter=str(status_filter) if status_filter else None,
        )
        md = render_quarantine_list_markdown(res)
        return {"text": md, "structured": res, "error": False}

    if action == "audit":
        res = audit_quarantine(root, manifest_path=manifest_path)
        md = render_quarantine_audit_markdown(res)
        return {
            "text": md,
            "structured": res,
            "error": bool(res.get("health_score", 100) < 60),
        }

    if action == "filter":
        mode = str(arguments.get("mode") or "k")
        res = filter_quarantine(root, manifest_path=manifest_path, mode=mode)
        args_str = res.get("pytest_args", "")
        md = (
            f"### Quarantine Pytest Filter\n\n"
            f"Active quarantined tests: `{res['active_count']}`\n\n"
            f"```bash\n{args_str}\n```"
        )
        return {"text": md, "structured": res, "error": False}

    if action in ("shadow_run", "shadow-run"):
        res = shadow_run_quarantine(root, manifest_path=manifest_path, timeout=timeout)
        md = f"### Quarantine Shadow Run\n\n{res.get('message', '')}"
        return {"text": md, "structured": res, "error": False}

    if action == "graduate":
        test_id = str(arguments.get("test_id") or "").strip()
        if not test_id:
            raise ToolError("test_id is required for graduate action")
        runs = _int_arg(arguments, "runs", 10)
        res = graduate_test(root, test_id, runs=runs, manifest_path=manifest_path)
        md = f"### Quarantine Graduation: {res.get('message', '')}"
        return {
            "text": md,
            "structured": res,
            "error": not res.get("graduated", False),
        }

    return {"text": "Unknown action", "structured": {}, "error": True}


def evaluate_blast_radius_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    files_val = arguments.get("files")
    if files_val is not None:
        if not isinstance(files_val, list) or not all(isinstance(f, str) for f in files_val):
            raise ToolError("files must be an array of strings")
        files = files_val
    else:
        files = None

    base_val = arguments.get("base")
    if base_val is not None and not isinstance(base_val, str):
        raise ToolError("base must be a string")
    base = base_val

    from sdetkit.dependency_map import (
        evaluate_blast_radius,
        render_blast_radius_markdown,
    )

    report = evaluate_blast_radius(root, files=files, base=base)
    md = render_blast_radius_markdown(report)
    is_error = bool(report.get("risk_tier") == "CRITICAL")
    return {
        "text": md,
        "structured": report,
        "error": is_error,
    }


def heal_workspace_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    apply = _bool_arg(arguments, "apply", False)
    verify = _bool_arg(arguments, "verify", True)
    target_test_val = arguments.get("target_test")
    if target_test_val is not None and not isinstance(target_test_val, str):
        raise ToolError("target_test must be a string")
    target_test = target_test_val
    log_text_val = arguments.get("log_text")
    if log_text_val is not None and not isinstance(log_text_val, str):
        raise ToolError("log_text must be a string")
    log_text = log_text_val

    from sdetkit.auto_fix import heal_workspace, render_heal_markdown

    report = heal_workspace(
        root,
        apply=apply,
        verify=verify,
        target_test=target_test,
        log_text=log_text,
        timeout=timeout,
    )
    md = render_heal_markdown(report)
    is_error = report.get("verdict") in ("NO_SHIP", "REVIEW_REQUIRED")
    return {
        "text": md,
        "structured": report,
        "error": is_error,
    }


def inject_chaos_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string")
    target = target_val

    profile = str(arguments.get("profile") or "combined")
    if profile not in ("combined", "latency", "race", "memory", "transient_error"):
        raise ToolError("profile must be one of: combined, latency, race, memory, transient_error")

    latency_ms = arguments.get("latency_ms", 50)
    if not isinstance(latency_ms, int) or latency_ms < 0:
        raise ToolError("latency_ms must be a non-negative integer")

    jitter_ms = arguments.get("jitter_ms", 25)
    if not isinstance(jitter_ms, int) or jitter_ms < 0:
        raise ToolError("jitter_ms must be a non-negative integer")

    switch_interval_us = arguments.get("switch_interval_us", 10)
    if not isinstance(switch_interval_us, int) or switch_interval_us < 0:
        raise ToolError("switch_interval_us must be a non-negative integer")

    memory_mb = arguments.get("memory_mb", 0)
    if not isinstance(memory_mb, int) or memory_mb < 0:
        raise ToolError("memory_mb must be a non-negative integer")

    fault_rate = arguments.get("fault_rate", 0.0)
    if not isinstance(fault_rate, (int, float)) or not 0.0 <= fault_rate <= 1.0:
        raise ToolError("fault_rate must be a number between 0.0 and 1.0")

    runs = arguments.get("runs", 3)
    if not isinstance(runs, int) or runs < 1:
        raise ToolError("runs must be a positive integer")

    from sdetkit.flake_hunter import inject_chaos, render_chaos_markdown

    report = inject_chaos(
        root,
        target=target,
        profile=profile,
        latency_ms=latency_ms,
        jitter_ms=jitter_ms,
        switch_interval_us=switch_interval_us,
        memory_mb=memory_mb,
        fault_rate=float(fault_rate),
        runs=runs,
        timeout=timeout,
    )
    md = render_chaos_markdown(report)
    is_error = report.get("verdict") in ("BRITTLE", "BROKEN_BASELINE")
    return {
        "text": md,
        "structured": report,
        "error": is_error,
    }


def shard_test_suite_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    nodes = arguments.get("nodes", 4)
    if not isinstance(nodes, int) or nodes < 1:
        raise ToolError("nodes must be a positive integer")

    index_val = arguments.get("index")
    if index_val is not None and (not isinstance(index_val, int) or index_val < 0):
        raise ToolError("index must be a non-negative integer")
    index = index_val

    use_cache = _bool_arg(arguments, "use_cache", False)

    test_files_val = arguments.get("test_files")
    if test_files_val is not None:
        if not isinstance(test_files_val, list) or not all(
            isinstance(f, str) for f in test_files_val
        ):
            raise ToolError("test_files must be a list of strings")
    test_files = test_files_val

    from sdetkit.dependency_map import render_shard_markdown, shard_test_suite

    report = shard_test_suite(
        root,
        nodes=nodes,
        index=index,
        test_files=test_files,
        use_cache=use_cache,
    )
    md = render_shard_markdown(report)
    return {
        "text": md,
        "structured": report,
        "error": False,
    }


def query_reliability_trends_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    days = arguments.get("days", 30)
    if not isinstance(days, int) or days < 1:
        raise ToolError("days must be a positive integer")

    metric = str(arguments.get("metric", "all")).lower()
    if metric not in ("all", "health", "mutation", "quarantine", "rvi"):
        raise ToolError("metric must be one of: all, health, mutation, quarantine, rvi")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "trend.json"
        summary_out = out / "summary.md"
        args = [
            "trend",
            "--root",
            str(root),
            "--days",
            str(days),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload,
    }


def classify_flake_risk_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string")
    target = target_val

    max_risk_val = arguments.get("max_risk", 50)
    if (
        isinstance(max_risk_val, bool)
        or not isinstance(max_risk_val, int)
        or not 0 <= max_risk_val <= 100
    ):
        raise ToolError("max_risk must be a whole number between 0 and 100")
    max_risk = max_risk_val

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "genome.json"
        summary_out = out / "summary.md"
        args = [
            "genome",
            "--root",
            str(root),
            "--max-risk",
            str(max_risk),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
            *([target] if target else []),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") == "REJECT"),
    }


def run_polyglot_tests_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string")
    target = target_val

    langs_val = arguments.get("languages")
    languages_arg: list[str] = []
    if langs_val is not None:
        if isinstance(langs_val, list):
            if not all(isinstance(x, str) for x in langs_val):
                raise ToolError("languages must be a list of strings")
            languages_arg = ["--languages", ",".join(langs_val)]
        elif isinstance(langs_val, str):
            languages_arg = ["--languages", langs_val]
        else:
            raise ToolError("languages must be a string or list of strings")

    fail_fast = _bool_arg(arguments, "fail_fast", False)
    runner_timeout = _int_arg(arguments, "timeout", min(timeout, 120))

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "polyglot.json"
        summary_out = out / "summary.md"
        args = [
            "polyglot",
            "--root",
            str(root),
            "--timeout",
            str(runner_timeout),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
            *(["--fail-fast"] if fail_fast else []),
            *languages_arg,
            *([target] if target else []),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") in ("FAIL", "NOT_RUN")),
    }


def profile_performance_regression_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string")
    target = target_val or "tests/"

    iterations_val = arguments.get("iterations", 3)
    if (
        isinstance(iterations_val, bool)
        or not isinstance(iterations_val, int)
        or not 1 <= iterations_val <= 50
    ):
        raise ToolError("iterations must be a whole number between 1 and 50")
    iterations = iterations_val

    max_reg_val = arguments.get("max_regression_percent", 15.0)
    if isinstance(max_reg_val, bool) or not isinstance(max_reg_val, (int, float)):
        raise ToolError("max_regression_percent must be a number")
    max_regression = float(max_reg_val)

    baseline_val = arguments.get("baseline")
    if baseline_val is not None and not isinstance(baseline_val, str):
        raise ToolError("baseline must be a string path")

    save_baseline_val = arguments.get("save_baseline")
    if save_baseline_val is not None and not isinstance(save_baseline_val, str):
        raise ToolError("save_baseline must be a string path")

    runner_timeout = _int_arg(arguments, "timeout", min(timeout, 60))

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "perf.json"
        summary_out = out / "summary.md"
        args = [
            "perf",
            "--root",
            str(root),
            "--iterations",
            str(iterations),
            "--max-regression",
            str(max_regression),
            "--timeout",
            str(runner_timeout),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
            *(["--baseline", baseline_val] if baseline_val else []),
            *(["--save-baseline", save_baseline_val] if save_baseline_val else []),
            target,
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") in ("REGRESSION", "FAIL")),
    }


def audit_supply_chain_provenance_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    policy_val = arguments.get("policy", "permissive")
    if policy_val not in ("permissive", "allow-copyleft"):
        raise ToolError("policy must be 'permissive' or 'allow-copyleft'")

    allow_unpinned = _bool_arg(arguments, "allow_unpinned", False)

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "provenance.json"
        summary_out = out / "summary.md"
        args = [
            "provenance",
            str(root),
            "--policy",
            policy_val,
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
            *(["--allow-unpinned"] if allow_unpinned else []),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") == "FAIL"),
    }


def extract_agent_context_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    log_val = arguments.get("log")
    if log_val is not None and not isinstance(log_val, str):
        raise ToolError("log must be a string")

    log_file_val = arguments.get("log_file")
    if log_file_val is not None and not isinstance(log_file_val, str):
        raise ToolError("log_file must be a string path")

    max_tok_val = arguments.get("max_tokens", 1500)
    if (
        isinstance(max_tok_val, bool)
        or not isinstance(max_tok_val, int)
        or not 100 <= max_tok_val <= 100000
    ):
        raise ToolError("max_tokens must be an integer between 100 and 100000")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "context.json"
        summary_out = out / "summary.md"
        in_log = out / "raw.log"

        log_content = log_val or ""
        if not log_content and log_file_val:
            log_p = (
                root / log_file_val if not Path(log_file_val).is_absolute() else Path(log_file_val)
            )
            if log_p.is_file():
                log_content = _read(log_p)

        in_log.write_text(log_content, encoding="utf-8")

        args = [
            "context",
            str(in_log),
            "--root",
            str(root),
            "--max-tokens",
            str(max_tok_val),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or completed.stdout or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(not payload.get("target_file")),
    }


def generate_release_dossier_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    title_val = arguments.get("title")
    if title_val is not None and not isinstance(title_val, str):
        raise ToolError("title must be a string")

    format_val = arguments.get("format", "md")
    if format_val not in ("html", "json", "md", "text"):
        raise ToolError("format must be one of html, json, md, text")

    step_summary_val = arguments.get("step_summary", False)
    if not isinstance(step_summary_val, bool):
        raise ToolError("step_summary must be a boolean")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "dossier.json"
        body_out = out / "output.txt"

        args = [
            "release-room",
            str(root),
            "--format",
            str(format_val),
            "--out",
            str(body_out),
            "--json-out",
            str(json_out),
        ]
        if title_val:
            args.extend(["--title", str(title_val)])
        if step_summary_val:
            args.append("--step-summary")

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        text = _read(body_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": text,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") not in ("SHIP", "PASS")),
    }


def bisect_flaky_test_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if not isinstance(target_val, str) or not target_val.strip():
        raise ToolError("target must be a non-empty string test path or test id")

    good_ref_val = arguments.get("good_ref")
    if good_ref_val is not None and not isinstance(good_ref_val, str):
        raise ToolError("good_ref must be a string ref")

    bad_ref_val = arguments.get("bad_ref", "HEAD")
    if not isinstance(bad_ref_val, str):
        raise ToolError("bad_ref must be a string ref")

    runs_val = arguments.get("runs", 3)
    if isinstance(runs_val, bool) or not isinstance(runs_val, int) or not 1 <= runs_val <= 50:
        raise ToolError("runs must be an integer between 1 and 50")

    max_commits_val = arguments.get("max_commits", 15)
    if (
        isinstance(max_commits_val, bool)
        or not isinstance(max_commits_val, int)
        or not 1 <= max_commits_val <= 100
    ):
        raise ToolError("max_commits must be an integer between 1 and 100")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "bisect.json"
        summary_out = out / "summary.md"

        args = [
            "bisect",
            str(target_val),
            "--repo-root",
            str(root),
            "--bad",
            str(bad_ref_val),
            "--runs",
            str(runs_val),
            "--max-commits",
            str(max_commits_val),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if good_ref_val:
            args.extend(["--good", str(good_ref_val)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload
        or bool(payload.get("verdict") not in ("ATTRIBUTED", "NOT_REPRODUCED")),
    }


def evaluate_reliability_slo_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    runs_val = arguments.get("runs_path")
    if runs_val is not None and not isinstance(runs_val, str):
        raise ToolError("runs_path must be a string path")

    policy_val = arguments.get("policy_path")
    if policy_val is not None and not isinstance(policy_val, str):
        raise ToolError("policy_path must be a string path")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    max_flake_val = arguments.get("max_flakiness_percent")
    if max_flake_val is not None and (
        isinstance(max_flake_val, bool)
        or not isinstance(max_flake_val, (int, float))
        or not 0 <= max_flake_val <= 100
    ):
        raise ToolError("max_flakiness_percent must be a number between 0 and 100")

    max_latency_val = arguments.get("max_p95_latency_seconds")
    if max_latency_val is not None and (
        isinstance(max_latency_val, bool)
        or not isinstance(max_latency_val, (int, float))
        or max_latency_val < 0
    ):
        raise ToolError("max_p95_latency_seconds must be a non-negative number")

    min_cov_val = arguments.get("min_change_coverage_percent")
    if min_cov_val is not None and (
        isinstance(min_cov_val, bool)
        or not isinstance(min_cov_val, (int, float))
        or not 0 <= min_cov_val <= 100
    ):
        raise ToolError("min_change_coverage_percent must be a number between 0 and 100")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "slo.json"
        summary_out = out / "summary.md"

        args = [
            "slo",
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if runs_val:
            args.extend(["--runs", str(runs_val)])
        if policy_val:
            args.extend(["--policy", str(policy_val)])
        if max_flake_val is not None:
            args.extend(["--max-flakiness", str(max_flake_val)])
        if max_latency_val is not None:
            args.extend(["--max-p95-latency", str(max_latency_val)])
        if min_cov_val is not None:
            args.extend(["--min-coverage", str(min_cov_val)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") == "BREACHED"),
    }


def cluster_failure_signatures_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    input_val = arguments.get("input_path")
    if input_val is not None and not isinstance(input_val, str):
        raise ToolError("input_path must be a string path")

    min_sim_val = arguments.get("min_similarity", 0.65)
    if (
        isinstance(min_sim_val, bool)
        or not isinstance(min_sim_val, (int, float))
        or not 0.0 <= min_sim_val <= 1.0
    ):
        raise ToolError("min_similarity must be a number between 0.0 and 1.0")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "cluster.json"
        summary_out = out / "summary.md"

        args = [
            "cluster",
            "--repo-root",
            str(root),
            "--min-similarity",
            str(min_sim_val),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if input_val:
            args.extend(["--input", str(input_val)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload
        or bool(payload.get("cluster_count", 0) > 0 and not payload.get("clusters")),
    }


def run_shadow_qualification_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string")

    profiles_val = arguments.get("profiles")
    if profiles_val is not None and (
        not isinstance(profiles_val, list) or not all(isinstance(p, str) for p in profiles_val)
    ):
        raise ToolError("profiles must be a list of strings")

    timeout_val = arguments.get("timeout_seconds")
    if timeout_val is not None and (
        isinstance(timeout_val, bool)
        or not isinstance(timeout_val, (int, float))
        or timeout_val <= 0
    ):
        raise ToolError("timeout_seconds must be a positive number")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "shadow.json"
        summary_out = out / "summary.md"

        args = [
            "shadow",
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if target_val:
            args.append(str(target_val))
        if profiles_val:
            args.extend(["--profiles", ",".join(profiles_val)])
        if timeout_val is not None:
            args.extend(["--timeout", str(timeout_val)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") not in ("QUALIFIED",)),
    }


def evaluate_release_ship_gate_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    tier_val = arguments.get("tier", "auto")
    if tier_val not in ("auto", "1", "2", "3"):
        raise ToolError("tier must be one of 'auto', '1', '2', '3'")

    blast_radius_val = arguments.get("blast_radius")
    if blast_radius_val is not None and (
        isinstance(blast_radius_val, bool)
        or not isinstance(blast_radius_val, (int, float))
        or not 0.0 <= blast_radius_val <= 100.0
    ):
        raise ToolError("blast_radius must be a number between 0.0 and 100.0")

    offline_strict_val = arguments.get("offline_strict", False)
    if not isinstance(offline_strict_val, bool):
        raise ToolError("offline_strict must be a boolean")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "ship.json"
        summary_out = out / "summary.md"

        args = [
            "ship",
            "--repo-root",
            str(root),
            "--tier",
            str(tier_val),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if blast_radius_val is not None:
            args.extend(["--blast-radius", str(blast_radius_val)])
        if offline_strict_val:
            args.append("--offline-strict")

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") not in ("SHIP", "REVIEW")),
    }


def query_ci_cache_and_finops_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = Path(arguments.get("repo_root") or cwd).resolve()
    action = str(arguments.get("action") or "finops_ledger")
    if action not in ("finops_ledger", "inspect_cache", "shard_status"):
        raise ToolError("action must be one of 'finops_ledger', 'inspect_cache', 'shard_status'")

    format_val = str(arguments.get("format") or "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "output.json"
        summary_out = out / "summary.md"

        if action in ("inspect_cache", "shard_status"):
            args = [
                "shard",
                "--repo-root",
                str(root),
                "--cache",
                "--format",
                "json",
                "--out",
                str(json_out),
            ]
        else:
            args = [
                "trend",
                "--repo-root",
                str(root),
                "--finops",
                "--format",
                "json",
                "--out",
                str(json_out),
                "--summary-out",
                str(summary_out),
            ]
            if (
                "ci_runner_cost_per_minute" in arguments
                and arguments["ci_runner_cost_per_minute"] is not None
            ):
                args.extend(["--ci-rate", str(arguments["ci_runner_cost_per_minute"])])
            if (
                "engineer_hourly_rate" in arguments
                and arguments["engineer_hourly_rate"] is not None
            ):
                args.extend(["--dev-rate", str(arguments["engineer_hourly_rate"])])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload,
    }


def advise_operational_remediation_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    target_val = arguments.get("target")
    if target_val is not None and not isinstance(target_val, str):
        raise ToolError("target must be a string path")

    log_text_val = arguments.get("log")
    if log_text_val is not None and not isinstance(log_text_val, str):
        raise ToolError("log must be a string")

    log_path_val = arguments.get("log_path")
    if log_path_val is not None and not isinstance(log_path_val, str):
        raise ToolError("log_path must be a string path")

    blast_radius_val = arguments.get("blast_radius")
    if blast_radius_val is not None and (
        isinstance(blast_radius_val, bool)
        or not isinstance(blast_radius_val, (int, float))
        or not 0.0 <= blast_radius_val <= 100.0
    ):
        raise ToolError("blast_radius must be a number between 0.0 and 100.0")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "advise.json"
        summary_out = out / "summary.md"

        args = [
            "advise",
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if target_val:
            args.extend(["--target", str(target_val)])

        if log_text_val:
            temp_log = out / "failure.log"
            temp_log.write_text(log_text_val, encoding="utf-8")
            args.extend(["--log", str(temp_log)])
        elif log_path_val:
            args.extend(["--log", str(log_path_val)])

        if blast_radius_val is not None:
            args.extend(["--blast-radius", str(blast_radius_val)])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            # Output file missing or malformed JSON; report empty payload.
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") in ("NO_SHIP", "NOT_RUN")),
    }


def replay_test_capsule_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    capsule_path_val = arguments.get("capsule_path")
    if not isinstance(capsule_path_val, str) or not capsule_path_val.strip():
        raise ToolError("capsule_path must be a non-empty string path")

    timeout_val = arguments.get("timeout_seconds")
    if timeout_val is not None and (
        isinstance(timeout_val, bool)
        or not isinstance(timeout_val, (int, float))
        or timeout_val <= 0
    ):
        raise ToolError("timeout_seconds must be a positive number")

    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    with tempfile.TemporaryDirectory(prefix="sdetkit-mcp-") as temp_dir:
        out = Path(temp_dir)
        json_out = out / "replay.json"
        summary_out = out / "summary.md"

        args = [
            "replay",
            capsule_path_val,
            "--repo-root",
            str(root),
            "--format",
            "json",
            "--out",
            str(json_out),
            "--summary-out",
            str(summary_out),
        ]
        if timeout_val:
            args.extend(["--timeout", str(int(timeout_val))])

        completed = _sdetkit(args, cwd=root, timeout=timeout)
        try:
            payload = json.loads(_read(json_out) or "{}")
        except ValueError:
            # Replay output file missing or invalid JSON; report empty payload.
            payload = {}
        summary = _read(summary_out).strip() or completed.stdout.strip() or completed.stderr.strip()

    return {
        "text": summary,
        "structured": payload,
        "error": not payload or bool(payload.get("verdict") not in ("PASSED", "REPRODUCED")),
    }


def audit_test_suite_bloat_tool(
    arguments: Mapping[str, Any], *, cwd: Path, timeout: int
) -> JsonObject:
    root = _repo_root(arguments, cwd)
    targets_val = arguments.get("targets")
    targets_list: list[str] = []
    if targets_val is not None:
        if isinstance(targets_val, list):
            targets_list = [str(x) for x in targets_val if str(x).strip()]
        elif isinstance(targets_val, str) and targets_val.strip():
            targets_list = [targets_val.strip()]

    min_dur = arguments.get("min_duration")
    if min_dur is not None and (
        isinstance(min_dur, bool) or not isinstance(min_dur, (int, float)) or min_dur < 0
    ):
        raise ToolError("min_duration must be a non-negative number")

    max_bloat = arguments.get("max_bloat_score")
    if max_bloat is not None and (
        isinstance(max_bloat, bool) or not isinstance(max_bloat, (int, float)) or max_bloat < 0
    ):
        raise ToolError("max_bloat_score must be a non-negative number")

    strict = _bool_arg(arguments, "strict", False)
    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    from sdetkit.dependency_map import (
        audit_test_suite_bloat,
        render_prune_markdown,
        render_prune_text,
    )

    report = audit_test_suite_bloat(
        root=root,
        targets=targets_list or None,
        min_duration=float(min_dur) if min_dur is not None else 1.0,
        max_bloat_score=float(max_bloat) if max_bloat is not None else None,
        strict=strict,
    )

    if format_val == "json":
        summary = json.dumps(report, indent=2, sort_keys=True)
    elif format_val == "text":
        summary = render_prune_text(report).strip()
    else:
        summary = render_prune_markdown(report).strip()

    return {
        "text": summary,
        "structured": report,
        "error": not report.get("ok", True),
    }


def audit_mock_purity_tool(arguments: Mapping[str, Any], *, cwd: Path, timeout: int) -> JsonObject:
    del timeout
    root = _repo_root(arguments, cwd=cwd)

    targets_val = arguments.get("targets")
    targets_list: list[str] = []
    if targets_val is not None:
        if isinstance(targets_val, list):
            targets_list = [str(x) for x in targets_val if str(x).strip()]
        elif isinstance(targets_val, str) and targets_val.strip():
            targets_list = [targets_val.strip()]

    min_sc = arguments.get("min_score")
    if min_sc is not None and (
        isinstance(min_sc, bool) or not isinstance(min_sc, (int, float)) or min_sc < 0
    ):
        raise ToolError("min_score must be a non-negative number")

    strict = _bool_arg(arguments, "strict", False)
    format_val = arguments.get("format", "md")
    if format_val not in ("text", "json", "md"):
        raise ToolError("format must be one of 'text', 'json', 'md'")

    from sdetkit.flake_hunter import (
        audit_mock_purity,
        render_mock_purity_markdown,
        render_mock_purity_text,
    )

    report = audit_mock_purity(
        root=root,
        targets=targets_list or None,
        min_score=float(min_sc) if min_sc is not None else None,
        strict=strict,
    )

    if format_val == "json":
        summary = json.dumps(report, indent=2, sort_keys=True)
    elif format_val == "text":
        summary = render_mock_purity_text(report).strip()
    else:
        summary = render_mock_purity_markdown(report).strip()

    return {
        "text": summary,
        "structured": report,
        "error": not report.get("ok", True),
    }


HANDLERS: dict[str, Callable[..., JsonObject]] = {
    "attack": attack_tool,
    "verify_change": verify_change_tool,
    "gate_fast": gate_fast_tool,
    "doctor": doctor_tool,
    "diagnose_failure": diagnose_failure_tool,
    "run_mutation": run_mutation_tool,
    "auto_fix": auto_fix_tool,
    "hunt_flakes": hunt_flakes_tool,
    "select_impacted_tests": select_impacted_tests_tool,
    "manage_test_quarantine": manage_test_quarantine_tool,
    "evaluate_blast_radius": evaluate_blast_radius_tool,
    "heal_workspace": heal_workspace_tool,
    "inject_chaos": inject_chaos_tool,
    "shard_test_suite": shard_test_suite_tool,
    "query_reliability_trends": query_reliability_trends_tool,
    "classify_flake_risk": classify_flake_risk_tool,
    "run_polyglot_tests": run_polyglot_tests_tool,
    "profile_performance_regression": profile_performance_regression_tool,
    "audit_supply_chain_provenance": audit_supply_chain_provenance_tool,
    "extract_agent_context": extract_agent_context_tool,
    "generate_release_dossier": generate_release_dossier_tool,
    "bisect_flaky_test": bisect_flaky_test_tool,
    "evaluate_reliability_slo": evaluate_reliability_slo_tool,
    "cluster_failure_signatures": cluster_failure_signatures_tool,
    "run_shadow_qualification": run_shadow_qualification_tool,
    "evaluate_release_ship_gate": evaluate_release_ship_gate_tool,
    "query_ci_cache_and_finops": query_ci_cache_and_finops_tool,
    "advise_operational_remediation": advise_operational_remediation_tool,
    "replay_test_capsule": replay_test_capsule_tool,
    "audit_test_suite_bloat": audit_test_suite_bloat_tool,
    "audit_mock_purity": audit_mock_purity_tool,
}


def _result(request_id: Any, result: JsonObject) -> JsonObject:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> JsonObject:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


class Server:
    """One MCP session: answers requests, ignores notifications."""

    def __init__(self, *, cwd: Path, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> None:
        self.cwd = cwd
        self.timeout = timeout

    def handle(self, message: Any) -> JsonObject | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
        method = message.get("method")
        if "id" not in message:
            return None  # a notification, such as notifications/initialized
        request_id = message["id"]
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            requested = str(params.get("protocolVersion") or "")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _result(
                request_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": tool_version()},
                    "instructions": instructions(),
                },
            )
        if method == "ping":
            return _result(request_id, {})
        if method == "tools/list":
            return _result(request_id, {"tools": tool_list()})
        if method == "tools/call":
            return self._call(request_id, params)
        return _error(request_id, METHOD_NOT_FOUND, f"unknown method: {method}")

    def _call(self, request_id: Any, params: Mapping[str, Any]) -> JsonObject:
        name = params.get("name")
        handler = HANDLERS.get(str(name))
        if handler is None:
            return _error(request_id, INVALID_PARAMS, f"unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(request_id, INVALID_PARAMS, "arguments must be an object")
        try:
            outcome = handler(arguments, cwd=self.cwd, timeout=self.timeout)
        except (ToolError, OSError, subprocess.TimeoutExpired) as exc:
            return _result(
                request_id,
                {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            )
        except Exception as exc:
            # A bug in one tool must not end the session: report it and keep serving.
            traceback.print_exc(file=sys.stderr)
            return _result(
                request_id,
                {
                    "content": [
                        {"type": "text", "text": f"{name} failed: {type(exc).__name__}: {exc}"}
                    ],
                    "isError": True,
                },
            )
        return _result(
            request_id,
            {
                "content": [{"type": "text", "text": outcome["text"]}],
                "structuredContent": outcome["structured"],
                "isError": bool(outcome["error"]),
            },
        )


def serve(stdin: TextIO, stdout: TextIO, *, cwd: Path, timeout: int) -> None:
    server = Server(cwd=cwd, timeout=timeout)
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response: JsonObject | None = _error(None, PARSE_ERROR, "invalid JSON")
        else:
            try:
                response = server.handle(message)
            except Exception as exc:
                # Last resort: answer the request with an error instead of exiting.
                traceback.print_exc(file=sys.stderr)
                request_id = message.get("id") if isinstance(message, dict) else None
                response = _error(request_id, INTERNAL_ERROR, f"internal error: {exc}")
        if response is not None:
            stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    import argparse

    proven, experimental = _names()
    listed = f"The tools: {', '.join(proven)}. "
    if experimental:
        listed += (
            "Experimental tools, whose commands are not yet proven against planted defects: "
            f"{', '.join(experimental)}. "
        )
    parser = argparse.ArgumentParser(
        prog="sdetkit mcp",
        description=(
            "Serve SDETKit to coding agents over the Model Context Protocol (stdio). "
            f"{listed}"
            "Add it to an agent, for example `claude mcp add sdetkit -- python -m sdetkit mcp`."
        ),
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Longest a tool may run",
    )
    args = parser.parse_args(argv)
    serve(sys.stdin, sys.stdout, cwd=Path.cwd(), timeout=args.timeout_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
