"""`sdetkit shard`: split a test suite across workers by expected duration, with a content-hash test cache."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import time
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path

from .dependencies import _SKIPPED_DIRS, JsonObject
from .impact import build_import_graph

# =============================================================================
# Duration-Weighted Predictive Test Sharding & Subtree Caching Engine
# =============================================================================

SHARD_SCHEMA_VERSION = "sdetkit.shard.v1"


CACHE_SCHEMA_VERSION = "sdetkit.test_cache.v1"


DEFAULT_TEST_CACHE_PATH = ".sdetkit/test_cache.json"


def _estimate_test_duration(test_path: Path) -> float:
    """Estimate test execution duration from code metrics or historical records."""
    if not test_path.is_file():
        return 1.0

    try:
        content = test_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 1.0

    lines = content.splitlines()
    num_lines = len(lines)
    num_tests = len(
        [
            line
            for line in lines
            if line.strip().startswith("def test_") or line.strip().startswith("async def test_")
        ]
    )
    if num_tests == 0:
        num_tests = 1

    # Base duration 0.5s + 0.15s per test function + 0.002s per line of code
    est = 0.5 + (num_tests * 0.15) + (num_lines * 0.002)
    return round(max(0.2, est), 3)


def _file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


sha256_file = _file_sha256


def compute_ast_closure_hash(
    test_rel: str,
    root: Path,
    file_dep_graph: Mapping[str, set[str]],
    file_hashes: dict[str, str],
) -> str:
    visited: set[str] = set()
    queue = deque([test_rel])
    while queue:
        curr = queue.popleft()
        if curr in visited:
            continue
        visited.add(curr)
        for dep in file_dep_graph.get(curr, set()):
            if dep not in visited:
                queue.append(dep)

    combined_entries: list[str] = []
    for f in sorted(visited):
        if f not in file_hashes:
            file_hashes[f] = _file_sha256(root / f)
        combined_entries.append(f"{f}:{file_hashes[f]}")

    return hashlib.sha256(";".join(combined_entries).encode("utf-8")).hexdigest()


NON_PYTHON_FIXTURE_EXTENSIONS: tuple[str, ...] = (
    ".sql",
    ".json",
    ".yaml",
    ".yml",
    ".csv",
    ".toml",
    ".xml",
    ".txt",
    ".graphql",
    ".proto",
)


FIXTURE_DIRECTORY_NAMES: tuple[str, ...] = (
    "fixtures",
    "data",
    "test_data",
    "testdata",
    "cassettes",
    "snapshots",
)


def find_associated_fixtures(test_rel: str, root: Path) -> list[str]:
    """Discover non-Python fixture files associated with a test module."""
    test_path = root / test_rel
    parent = test_path.parent
    discovered: set[str] = set()

    stem = test_path.stem
    clean_stem = stem[5:] if stem.startswith("test_") else stem

    # 1. Direct name-matching fixtures in the same directory
    if parent.is_dir():
        try:
            for item in parent.iterdir():
                if item.is_file() and item.suffix in NON_PYTHON_FIXTURE_EXTENSIONS:
                    if item.stem.startswith(stem) or item.stem.startswith(clean_stem):
                        discovered.add(str(item.relative_to(root)).replace("\\", "/"))
        except OSError:
            # Skip test directory inspection if directory traversal error occurs.
            pass

        # 2. Adjacent fixture directories
        for fix_dir_name in FIXTURE_DIRECTORY_NAMES:
            fix_dir = parent / fix_dir_name
            if fix_dir.is_dir():
                try:
                    for item in fix_dir.rglob("*"):
                        if item.is_file() and item.suffix in NON_PYTHON_FIXTURE_EXTENSIONS:
                            discovered.add(str(item.relative_to(root)).replace("\\", "/"))
                except OSError:
                    # Skip sub-directory inspection if directory traversal error occurs.
                    pass

    # 3. Global project fixture directories
    for glob_dir in (root / "tests" / "fixtures", root / "fixtures", root / "tests" / "data"):
        if glob_dir.is_dir():
            try:
                for item in glob_dir.rglob("*"):
                    if item.is_file() and item.suffix in NON_PYTHON_FIXTURE_EXTENSIONS:
                        discovered.add(str(item.relative_to(root)).replace("\\", "/"))
            except OSError:
                # Skip global fixtures inspection if directory traversal error occurs.
                pass

    return sorted(discovered)


def compute_fixtures_hash(
    test_rel: str,
    root: Path,
    file_hashes: dict[str, str],
) -> str:
    """Compute deterministic SHA256 of all non-Python fixtures tied to a test."""
    fixtures = find_associated_fixtures(test_rel, root)
    if not fixtures:
        return ""

    entries: list[str] = []
    for f in fixtures:
        if f not in file_hashes:
            file_hashes[f] = _file_sha256(root / f)
        entries.append(f"{f}:{file_hashes[f]}")

    return hashlib.sha256(";".join(entries).encode("utf-8")).hexdigest()


def inspect_test_cache_smells(test_path: Path) -> tuple[bool, list[str]]:
    """Inspect AST of a test file to flag environment pollution, writes, or unmocked smells."""
    if not test_path.is_file():
        return (False, [])

    try:
        content = test_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(content, filename=str(test_path))
    except (SyntaxError, OSError) as exc:
        return (True, [f"PARSE_ERROR: {exc}"])

    smells: list[str] = []

    for node in ast.walk(tree):
        # 1. Environment and process mutation (ENV_POLLUTION)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "environ"
                ):
                    smells.append(f"ENV_POLLUTION: os.environ assignment at line {node.lineno}")
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "environ"
                ):
                    smells.append(f"ENV_POLLUTION: os.environ deletion at line {node.lineno}")
        elif isinstance(node, ast.Call):
            func = node.func
            # Method mutations on os.environ
            if isinstance(func, ast.Attribute) and func.attr in (
                "pop",
                "clear",
                "update",
                "setdefault",
            ):
                if isinstance(func.value, ast.Attribute) and func.value.attr == "environ":
                    smells.append(f"ENV_POLLUTION: os.environ.{func.attr} at line {node.lineno}")
            elif isinstance(func, ast.Attribute) and func.attr == "putenv":
                smells.append(f"ENV_POLLUTION: os.putenv at line {node.lineno}")
            elif isinstance(func, ast.Attribute) and func.attr in ("append", "insert"):
                if isinstance(func.value, ast.Attribute) and func.value.attr == "path":
                    smells.append(f"ENV_POLLUTION: sys.path modification at line {node.lineno}")

            # 2. Arbitrary sleep & unmocked clocks (CLOCK_SMELL)
            elif (isinstance(func, ast.Attribute) and func.attr == "sleep") or (
                isinstance(func, ast.Name) and func.id == "sleep"
            ):
                smells.append(f"CLOCK_SMELL: arbitrary sleep at line {node.lineno}")
            elif (
                isinstance(func, ast.Attribute)
                and func.attr in ("now", "utcnow", "time", "monotonic")
            ) or (isinstance(func, ast.Name) and func.id in ("time", "monotonic")):
                smells.append(f"CLOCK_SMELL: unmocked clock call at line {node.lineno}")

            # 3. Direct socket & HTTP network calls (NETWORK_SMELL)
            elif isinstance(func, ast.Attribute) and func.attr in (
                "socket",
                "create_connection",
                "urlopen",
            ):
                smells.append(f"NETWORK_SMELL: direct socket/network call at line {node.lineno}")

            # 4. Direct filesystem writes (FS_WRITE)
            elif isinstance(func, ast.Attribute) and func.attr in ("write_text", "write_bytes"):
                smells.append(f"FS_WRITE: direct file write at line {node.lineno}")
            elif (isinstance(func, ast.Name) and func.id == "open") or (
                isinstance(func, ast.Attribute) and func.attr == "open"
            ):
                for arg in node.args[1:]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if any(m in arg.value for m in ("w", "a", "x", "+")):
                            smells.append(f"FS_WRITE: writable open() mode at line {node.lineno}")
                            break

    return (len(smells) > 0, smells)


def compute_test_cache_receipt(
    test_rel: str,
    root: Path,
    file_dep_graph: Mapping[str, set[str]],
    file_hashes: dict[str, str],
    lockfile_hash: str = "",
    runtime_fingerprint: str = "",
) -> JsonObject:
    """Generate a content-addressable AST cache receipt for a test module."""
    test_path = root / test_rel
    ast_hash = _file_sha256(test_path) if test_path.is_file() else ""
    transitive_hash = compute_ast_closure_hash(test_rel, root, file_dep_graph, file_hashes)
    fixtures_hash = compute_fixtures_hash(test_rel, root, file_hashes)

    if not runtime_fingerprint:
        runtime_fingerprint = f"py{sys.version_info.major}{sys.version_info.minor}-{sys.platform}"

    if not lockfile_hash:
        for lock_name in ("poetry.lock", "Pipfile.lock", "uv.lock", "requirements.txt"):
            lp = root / lock_name
            if lp.is_file():
                lockfile_hash = _file_sha256(lp)
                break

    has_smell, smells = inspect_test_cache_smells(test_path)
    if has_smell:
        cacheable = False
        bypass_reasons = smells
        cache_key = ""
    else:
        cacheable = True
        bypass_reasons = []
        raw_key = (
            f"ast:{ast_hash};"
            f"transitive:{transitive_hash};"
            f"fixtures:{fixtures_hash};"
            f"lock:{lockfile_hash};"
            f"runtime:{runtime_fingerprint}"
        )
        cache_key = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    return {
        "schema_version": "1.0",
        "node_id": test_rel,
        "ast_subtree_sha256": ast_hash,
        "transitive_deps_sha256": transitive_hash,
        "fixtures_sha256": fixtures_hash,
        "lockfile_sha256": lockfile_hash,
        "runtime_fingerprint": runtime_fingerprint,
        "cacheable": cacheable,
        "cache_key": cache_key,
        "bypass_reasons": bypass_reasons,
    }


def shard_test_suite(
    root: Path,
    *,
    nodes: int = 4,
    index: int | None = None,
    test_files: Sequence[str] | None = None,
    use_cache: bool = False,
    cache_path: str | Path | None = None,
) -> JsonObject:
    """Partition tests across N workers using Longest Processing Time (LPT) balancing."""
    resolved_root = root.resolve()
    total_nodes = max(1, min(nodes, 128))
    target_idx = max(0, min(index, total_nodes - 1)) if index is not None else 0

    # 1. Discover or validate target test files
    tests_found: list[str] = []
    if test_files:
        tests_found = [str(f).replace("\\", "/") for f in test_files if str(f).strip()]
    else:
        tests_dir = resolved_root / "tests"
        if tests_dir.is_dir():
            for p in sorted(tests_dir.rglob("test_*.py")):
                if p.is_file():
                    tests_found.append(str(p.relative_to(resolved_root)).replace("\\", "/"))
        if not tests_found:
            for p in sorted(resolved_root.rglob("test_*.py")):
                if p.is_file() and not any(part in _SKIPPED_DIRS for part in p.parts):
                    tests_found.append(str(p.relative_to(resolved_root)).replace("\\", "/"))

    # 2. Subtree AST Caching & Smell Audit (if requested)
    cached_tests: list[str] = []
    active_tests: list[str] = []
    smell_bypassed_tests: list[str] = []
    current_cache_hashes: dict[str, str] = {}
    current_cache_receipts: dict[str, JsonObject] = {}
    saved_cache_hashes: dict[str, str] = {}
    avoided_duration_sec: float = 0.0

    cache_file = resolved_root / (cache_path if cache_path else DEFAULT_TEST_CACHE_PATH)
    if use_cache and cache_file.is_file():
        try:
            saved_data = json.loads(cache_file.read_text(encoding="utf-8"))
            if saved_data.get("schema_version") == CACHE_SCHEMA_VERSION:
                saved_cache_hashes = saved_data.get("hashes", {})
                if not saved_cache_hashes and "receipts" in saved_data:
                    for k, rec in saved_data.get("receipts", {}).items():
                        if isinstance(rec, dict) and "cache_key" in rec:
                            saved_cache_hashes[k] = rec["cache_key"]
        except (json.JSONDecodeError, OSError):
            saved_cache_hashes = {}

    import_graph = build_import_graph(resolved_root)
    file_hashes: dict[str, str] = {}

    for t in tests_found:
        receipt = compute_test_cache_receipt(
            t, resolved_root, import_graph.forward_graph, file_hashes
        )
        current_cache_receipts[t] = receipt
        cache_k = str(receipt.get("cache_key") or "")
        current_cache_hashes[t] = cache_k

        if use_cache:
            if not receipt.get("cacheable"):
                smell_bypassed_tests.append(t)
                active_tests.append(t)
            elif cache_k and t in saved_cache_hashes and saved_cache_hashes[t] == cache_k:
                cached_tests.append(t)
                p = resolved_root / t
                dur = _estimate_test_duration(p)
                avoided_duration_sec = round(avoided_duration_sec + dur, 3)
            else:
                active_tests.append(t)
        else:
            active_tests.append(t)

    # Distribute active tests or all tests if cache was not requested
    distribute_list = active_tests if (use_cache and active_tests) else tests_found
    if use_cache and not active_tests and tests_found:
        distribute_list = []

    # 3. Compute duration for each test and sort descending (LPT)
    test_durations: list[tuple[str, float]] = []
    for t in distribute_list:
        p = resolved_root / t
        dur = _estimate_test_duration(p)
        test_durations.append((t, dur))

    test_durations.sort(key=lambda x: x[1], reverse=True)

    # 4. Greedy Partitioning across N shards
    shard_allocations: list[list[str]] = [[] for _ in range(total_nodes)]
    shard_durations: list[float] = [0.0] * total_nodes

    for t, dur in test_durations:
        min_shard_idx = shard_durations.index(min(shard_durations))
        shard_allocations[min_shard_idx].append(t)
        shard_durations[min_shard_idx] = round(shard_durations[min_shard_idx] + dur, 3)

    total_est_duration = round(sum(shard_durations), 3)
    target_shard_duration = round(total_est_duration / total_nodes, 3) if total_nodes > 0 else 0.0
    max_shard_dur = max(shard_durations) if shard_durations else 0.0
    min_shard_dur = min(shard_durations) if shard_durations else 0.0
    balance_efficiency = (
        round((target_shard_duration / max_shard_dur) * 100.0, 1) if max_shard_dur > 0.0 else 100.0
    )

    shards_data: list[JsonObject] = []
    for i in range(total_nodes):
        files_for_shard = shard_allocations[i]
        shards_data.append(
            {
                "index": i,
                "file_count": len(files_for_shard),
                "estimated_duration": shard_durations[i],
                "files": files_for_shard,
                "pytest_args": " ".join(files_for_shard),
            }
        )

    selected = shards_data[target_idx] if target_idx < len(shards_data) else shards_data[0]

    return {
        "schema_version": SHARD_SCHEMA_VERSION,
        "nodes": total_nodes,
        "selected_index": target_idx,
        "balance_efficiency_pct": balance_efficiency,
        "total_tests_discovered": len(tests_found),
        "cached_tests_skipped": len(cached_tests),
        "cached_test_files": cached_tests,
        "smell_bypassed_tests_count": len(smell_bypassed_tests),
        "smell_bypassed_tests": smell_bypassed_tests,
        "avoided_duration_sec": avoided_duration_sec,
        "active_tests_distributed": len(distribute_list),
        "total_estimated_duration_sec": total_est_duration,
        "target_duration_per_shard_sec": target_shard_duration,
        "max_shard_duration_sec": max_shard_dur,
        "min_shard_duration_sec": min_shard_dur,
        "cache_used": use_cache,
        "shards": shards_data,
        "selected_shard": selected,
        "current_closure_hashes": current_cache_hashes,
        "cache_receipts": current_cache_receipts,
    }


def render_shard_markdown(report: JsonObject) -> str:
    nodes = report.get("nodes", 1)
    sel_idx = report.get("selected_index", 0)
    eff = report.get("balance_efficiency_pct", 100.0)
    total_tests = report.get("total_tests_discovered", 0)
    cached = report.get("cached_tests_skipped", 0)
    active = report.get("active_tests_distributed", 0)
    total_dur = report.get("total_estimated_duration_sec", 0.0)
    target_dur = report.get("target_duration_per_shard_sec", 0.0)
    max_dur = report.get("max_shard_duration_sec", 0.0)
    shards = report.get("shards") or []
    selected = report.get("selected_shard") or {}

    lines = [
        f"### [SHARD: {eff}% EFFICIENCY] SDETKit Duration-Weighted Test Sharding",
        "",
        f"- **Cluster Parallelism**: `{nodes} Nodes` (Target Duration: `{target_dur}s` / node)",
        f"- **Balance Efficiency**: `{eff}%` (Max node duration: `{max_dur}s`)",
        f"- **Test Distribution**: `{active} Active` ({cached} cached & skipped out of {total_tests} total)",
        f"- **Total Workload**: `{total_dur}s` total test time compressed into `{max_dur}s` wall-clock time",
        "",
        "#### Shard Partition Matrix",
        "| Shard Node | Tests Assigned | Estimated Runtime | Delta vs Target |",
        "| :--- | :--- | :--- | :--- |",
    ]

    for s in shards:
        idx = s.get("index", 0)
        cnt = s.get("file_count", 0)
        dur = s.get("estimated_duration", 0.0)
        delta = round(dur - target_dur, 2)
        marker = " [TARGET SHARD]" if idx == sel_idx else ""
        lines.append(f"| **Node {idx}**{marker} | `{cnt} files` | `{dur}s` | `{delta:+}s` |")

    lines.append("")
    lines.append(
        f"> **Selected Worker (Node {sel_idx})**: `{selected.get('file_count', 0)}` tests assigned (`{selected.get('estimated_duration', 0.0)}s`)"
    )
    lines.append("")
    pytest_args = selected.get("pytest_args", "")
    if pytest_args:
        lines.append("```bash")
        lines.append(f"pytest {pytest_args}")
        lines.append("```\n")

    return "\n".join(lines).strip() + "\n"


def shard_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sdetkit shard",
        description="Duration-weighted predictive test sharding and AST subtree caching.",
    )
    parser.add_argument(
        "--repo-root",
        "--root",
        "-r",
        dest="repo_root",
        default=".",
        help="Root directory of the repository (default: current dir)",
    )
    parser.add_argument(
        "--nodes", type=int, default=2, help="Number of parallel worker nodes (default: 2)"
    )
    parser.add_argument(
        "--index",
        type=int,
        default=0,
        help="Target worker index to output for execution (default: 0)",
    )
    parser.add_argument(
        "--cache",
        action="store_true",
        help="Enable AST subtree caching to skip unimpacted tests",
    )
    parser.add_argument(
        "--cache-manifest",
        default=None,
        help="Path to test cache manifest (default: .sdetkit/test_cache.json)",
    )
    parser.add_argument(
        "--save-cache",
        action="store_true",
        help="Save current AST subtree closure hashes to cache manifest",
    )
    parser.add_argument(
        "--format",
        choices=["md", "markdown", "json", "text", "args"],
        default="md",
        help="Output format (default: md)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Write JSON payload to a file",
    )
    parser.add_argument(
        "test_files",
        nargs="*",
        help="Explicit list of test files to partition (default: auto-discover)",
    )

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.repo_root).resolve()

    report = shard_test_suite(
        root=root,
        nodes=args.nodes,
        index=args.index,
        test_files=args.test_files if args.test_files else None,
        use_cache=args.cache,
        cache_path=args.cache_manifest,
    )

    if args.save_cache:
        c_path = root / (args.cache_manifest if args.cache_manifest else DEFAULT_TEST_CACHE_PATH)
        c_path.parent.mkdir(parents=True, exist_ok=True)
        cache_data = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "updated_at": str(time.time()),
            "hashes": report.get("current_closure_hashes", {}),
            "receipts": report.get("cache_receipts", {}),
            "avoided_duration_sec": report.get("avoided_duration_sec", 0.0),
        }
        c_path.write_text(json.dumps(cache_data, indent=2), encoding="utf-8")

        ledger_path = root / ".sdetkit" / "finops_ledger.jsonl"
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_entry = {
            "timestamp": time.time(),
            "iso_timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "avoided_compute_seconds": float(report.get("avoided_duration_sec", 0.0)),
            "cached_tests_count": int(report.get("cached_tests_skipped", 0)),
            "active_tests_count": int(report.get("active_tests_distributed", 0)),
            "source": "shard_cache",
        }
        with ledger_path.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(ledger_entry, separators=(",", ":")) + "\n")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.format == "json":
        print(json.dumps(report, indent=2))
    elif args.format == "args":
        print(report.get("selected_shard", {}).get("pytest_args", ""))
    elif args.format == "text":
        eff = report.get("balance_efficiency_pct", 100.0)
        sel = report.get("selected_shard", {})
        print(
            f"shards={report.get('nodes')} efficiency={eff}% node_{args.index}_files={sel.get('file_count')}"
        )
    else:
        print(render_shard_markdown(report))

    return 0
