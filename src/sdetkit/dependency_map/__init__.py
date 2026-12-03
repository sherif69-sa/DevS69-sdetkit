"""Which declared dependencies a repository uses, where, and what proves a change to them.

Also `sdetkit test-impact` (predictive test selection), `blast-radius`, `shard` and
`prune`. Each lives in its own module; this package keeps every name importable from
``sdetkit.dependency_map`` as before.

`sdetkit kits radar` and `sdetkit kits route-map` used to return fixed values: one
"Dependency risk" card, `runtime_core_packages: 1`, the query echoed back as the hotspot,
and `pytest -q` as the validation for every package. This package answers from the
repository instead: the dependencies pyproject.toml declares (runtime, extras and PEP 735
groups), the versions its lockfiles pin, the Python files that import each one (read with
`ast`, not by substring), and the narrowest pytest command that exercises it."""

from __future__ import annotations

from .blast_radius import BLAST_RADIUS_SCHEMA_VERSION as BLAST_RADIUS_SCHEMA_VERSION
from .blast_radius import CRITICAL_INFRASTRUCTURE_PATTERNS as CRITICAL_INFRASTRUCTURE_PATTERNS
from .blast_radius import PUBLIC_SURFACE_PREFIXES as PUBLIC_SURFACE_PREFIXES
from .blast_radius import blast_radius_main as blast_radius_main
from .blast_radius import evaluate_blast_radius as evaluate_blast_radius
from .blast_radius import render_blast_radius_markdown as render_blast_radius_markdown
from .cli import main as main
from .dependencies import _NAME as _NAME
from .dependencies import _SKIPPED_DIRS as _SKIPPED_DIRS
from .dependencies import HOT_PATH_MIN_FILES as HOT_PATH_MIN_FILES
from .dependencies import NARROW_TEST_LIMIT as NARROW_TEST_LIMIT
from .dependencies import RUNTIME_GROUP as RUNTIME_GROUP
from .dependencies import TIERS as TIERS
from .dependencies import Dependency as Dependency
from .dependencies import DependencyMap as DependencyMap
from .dependencies import JsonObject as JsonObject
from .dependencies import _impact_group as _impact_group
from .dependencies import _imports as _imports
from .dependencies import _installed_modules as _installed_modules
from .dependencies import _is_test_file as _is_test_file
from .dependencies import _module_names as _module_names
from .dependencies import _python_files as _python_files
from .dependencies import _requirement_name as _requirement_name
from .dependencies import build_map as build_map
from .dependencies import declared_dependencies as declared_dependencies
from .impact import GLOBAL_CONFIG_FILES as GLOBAL_CONFIG_FILES
from .impact import SCHEMA_VERSION as SCHEMA_VERSION
from .impact import ImportGraph as ImportGraph
from .impact import _is_test_path as _is_test_path
from .impact import _normalize_rel as _normalize_rel
from .impact import _resolve_relative_import as _resolve_relative_import
from .impact import analyze_impact as analyze_impact
from .impact import build_import_graph as build_import_graph
from .impact import detect_changed_files as detect_changed_files
from .impact import render_markdown as render_markdown
from .impact import run_impacted_tests as run_impacted_tests
from .prune import _SAFE_ASCII_MAP as _SAFE_ASCII_MAP
from .prune import _SENSITIVE_SUBSTRINGS as _SENSITIVE_SUBSTRINGS
from .prune import PRUNE_SCHEMA_VERSION as PRUNE_SCHEMA_VERSION
from .prune import _collect_fixture_references as _collect_fixture_references
from .prune import _count_test_assertions as _count_test_assertions
from .prune import _extract_called_symbols as _extract_called_symbols
from .prune import _extract_fixture_info as _extract_fixture_info
from .prune import _has_skip_or_xfail as _has_skip_or_xfail
from .prune import _is_assertion_call as _is_assertion_call
from .prune import _is_context_assertion as _is_context_assertion
from .prune import _safe_ident as _safe_ident
from .prune import _sanitize_report_payload as _sanitize_report_payload
from .prune import audit_test_suite_bloat as audit_test_suite_bloat
from .prune import prune_main as prune_main
from .prune import render_prune_markdown as render_prune_markdown
from .prune import render_prune_text as render_prune_text
from .sharding import CACHE_SCHEMA_VERSION as CACHE_SCHEMA_VERSION
from .sharding import DEFAULT_TEST_CACHE_PATH as DEFAULT_TEST_CACHE_PATH
from .sharding import FIXTURE_DIRECTORY_NAMES as FIXTURE_DIRECTORY_NAMES
from .sharding import NON_PYTHON_FIXTURE_EXTENSIONS as NON_PYTHON_FIXTURE_EXTENSIONS
from .sharding import SHARD_SCHEMA_VERSION as SHARD_SCHEMA_VERSION
from .sharding import _estimate_test_duration as _estimate_test_duration
from .sharding import _file_sha256 as _file_sha256
from .sharding import compute_ast_closure_hash as compute_ast_closure_hash
from .sharding import compute_fixtures_hash as compute_fixtures_hash
from .sharding import compute_test_cache_receipt as compute_test_cache_receipt
from .sharding import find_associated_fixtures as find_associated_fixtures
from .sharding import inspect_test_cache_smells as inspect_test_cache_smells
from .sharding import render_shard_markdown as render_shard_markdown
from .sharding import sha256_file as sha256_file
from .sharding import shard_main as shard_main
from .sharding import shard_test_suite as shard_test_suite
