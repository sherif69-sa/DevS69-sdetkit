"""Replay the field corpus's recorded regressions without executing upstream code."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from sdetkit.junit import failure_exit_code, read_report
from sdetkit.junit_comparison import compare_reports

CORPUS = Path(__file__).resolve().parents[1] / "tests" / "field_corpus" / "corpus.toml"
RUNNERS = {
    "python": "pytest",
    "node": "node",
    "go": "go",
    "rust": "cargo",
    "java": "maven",
    "cpp": "googletest",
}
PAIR_FIELDS = {
    "name",
    "url",
    "ecosystem",
    "repair",
    "parent",
    "child",
    "failures",
    "controls",
    "capture_sha256",
}
REVISION_FIELDS = {"commit", "tree", "job", "exit_code", "original_sha256", "report_sha256"}


class ComparisonError(ValueError):
    """The comparator contradicted the independent test expectations."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def hex_id(value: object, size: int) -> bool:
    return (
        isinstance(value, str)
        and bool(re.fullmatch(rf"[0-9a-f]{{{size}}}", value))
        and value != "0" * size
    )


def test_ids(value: Any) -> list[str]:
    require(
        isinstance(value, list) and all(isinstance(t, str) and t.strip() for t in value),
        "expected a list of nonempty test IDs",
    )
    return value


def validate_pair(pair: Any) -> None:
    require(isinstance(pair, dict) and pair.keys() == PAIR_FIELDS, "invalid regression pair fields")
    name = pair["name"]
    require(
        isinstance(name, str) and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name)),
        "invalid project name",
    )
    require(
        isinstance(pair["url"], str)
        and bool(re.fullmatch(r"https://github\.com/[\w-]+/[\w-][\w.-]*", pair["url"], re.ASCII)),
        "invalid upstream URL",
    )
    require(
        isinstance(pair["ecosystem"], str) and pair["ecosystem"] in RUNNERS, "unsupported ecosystem"
    )
    require(pair["repair"] in ("production", "test_fixture"), "unknown repair type")
    require(
        hex_id(pair["parent"], 40)
        and hex_id(pair["child"], 40)
        and pair["parent"] != pair["child"],
        "expected two distinct commit IDs",
    )
    ids = test_ids(pair["failures"]) + test_ids(pair["controls"])
    require(bool(pair["failures"]) and len(set(ids)) == len(ids), "missing or duplicate test IDs")


def verify_commit(repo: Path, revision: dict[str, Any]) -> None:
    """Read the stored Git headers. Do not check out, fetch or run any project files."""
    require((repo / ".git").exists(), "missing source checkout")
    commit = revision["commit"]
    process = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "--no-lazy-fetch",
            "-C",
            str(repo),
            "cat-file",
            "--batch",
        ],
        # GIT_DIR and related overrides must not redirect this read to a different checkout.
        env={k: v for k, v in os.environ.items() if k in {"PATH", "SystemRoot", "WINDIR"}},
        input=commit.encode() + b"\n",
        capture_output=True,
        timeout=15,
        check=False,
    )
    info, _, body = process.stdout.partition(b"\n")
    require(
        process.returncode == 0 and info.startswith(commit.encode() + b" commit "),
        f"cannot read pinned commit {commit}",
    )
    headers = body.partition(b"\n\n")[0].splitlines()
    require(
        bool(headers) and headers[0] == b"tree " + revision["tree"].encode(),
        "Git tree differs from the capture",
    )
    if "parent" in revision:
        parents = [line for line in headers if line.startswith(b"parent ")]
        require(
            parents == [b"parent " + revision["parent"].encode()],
            "expected a direct, single-parent fix",
        )


def read_capture(directory: Path, pair: dict[str, Any]) -> dict[str, Any]:
    path = directory / "capture.toml"
    require(not path.is_symlink() and path.is_file(), "missing or linked capture")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pair["capture_sha256"], "capture digest mismatch")
    capture = tomllib.loads(data.decode("utf-8"))
    require(
        capture.keys() == {"repository", "ecosystem", "repair", "runtime", "parent", "child"}
        and capture["repository"] == pair["url"]
        and capture["ecosystem"] == pair["ecosystem"]
        and capture["repair"] == pair["repair"]
        and isinstance(capture["runtime"], str)
        and bool(capture["runtime"].strip()),
        "capture metadata differs from the catalog",
    )
    runner = RUNNERS[pair["ecosystem"]]
    for side in ("parent", "child"):
        rev = capture[side]
        fields = REVISION_FIELDS | ({"parent"} if side == "child" else set())
        require(isinstance(rev, dict) and rev.keys() == fields, f"{side}: invalid capture fields")
        require(
            rev["commit"] == pair[side]
            and hex_id(rev["tree"], 40)
            and hex_id(rev["original_sha256"], 64),
            f"{side}: invalid source or original digest",
        )
        expected = failure_exit_code({"runner": runner}) if side == "parent" else 0
        require(
            type(rev["exit_code"]) is int and rev["exit_code"] == expected,
            f"{side}: unexpected {runner} exit code",
        )
        require(
            isinstance(rev["job"], str)
            and bool(
                re.fullmatch(
                    re.escape(pair["url"]) + r"/actions/runs/[1-9][0-9]*/job/[1-9][0-9]*",
                    rev["job"],
                )
            ),
            f"{side}: invalid upstream job link",
        )
    require(capture["child"]["parent"] == pair["parent"], "wrong recorded parent")
    for key in ("tree", "original_sha256", "report_sha256"):
        require(capture["parent"][key] != capture["child"][key], f"reused {key}")
    require(
        capture["parent"]["job"].split("/")[-1] != capture["child"]["job"].split("/")[-1],
        "reused CI job",
    )
    return capture


def replay(directory: Path, pair: dict[str, Any], checkouts: Path | None) -> dict[str, Any]:
    require(
        not directory.parent.is_symlink() and not directory.is_symlink(),
        "linked evidence directory",
    )
    capture = read_capture(directory, pair)
    failed = sorted(pair["failures"])
    paths = []
    expected = []
    for side in ("parent", "child"):
        revision = capture[side]
        if checkouts is not None:
            verify_commit(checkouts / pair["name"], revision)
        path = directory / f"{side}.xml"
        require(not path.is_symlink() and path.is_file(), f"{side}: missing or linked report")
        report = read_report(path)
        require(report.sha256 == revision["report_sha256"], f"{side}: changed report")
        outcomes = dict.fromkeys(pair["controls"], "passed")
        outcomes.update(dict.fromkeys(failed, "failed" if side == "parent" else "passed"))
        require(
            not report.errors and report.outcomes == outcomes, f"{side}: wrong test IDs or results"
        )
        paths.append(str(path.resolve()))
        expected.append(
            {
                "files": [{"name": path.name, "sha256": report.sha256, "tests": len(outcomes)}],
                "counts": {
                    k: list(outcomes.values()).count(k)
                    for k in ("passed", "failed", "skipped", "error")
                },
            }
        )

    # Both directions matter. A comparator that always accepts would pass just the first.
    observed = {}
    for first, second, key, status in (
        (0, 1, "fixed", "VERIFIED"),
        (1, 0, "regressions", "FAILED"),
    ):
        result = compare_reports([paths[first]], [[paths[second]]])
        if (
            result.get("status") != status
            or result.get("reasons") != []
            or result.get("inconsistent") != []
            or result.get("repeated_failures") != []
            or result.get("base") != expected[first]
            or len(result.get("runs", [])) != 1
        ):
            raise ComparisonError(f"expected {status} for {key}")
        run = result["runs"][0]
        if run.get("status") != status or any(
            run.get(field) != v for field, v in expected[second].items()
        ):
            raise ComparisonError(f"contradictory {key} report")
        differences = {field: ids for field, ids in run.get("comparison", {}).items() if ids}
        if differences != {key: failed}:
            raise ComparisonError(f"unexpected {key} comparison")
        observed[key] = differences[key]
    return {
        **{
            k: pair[k] for k in ("name", "ecosystem", "repair", "parent", "child", "capture_sha256")
        },
        **observed,
    }


def check(corpus: Path, checkouts: Path | None = None) -> dict[str, Any]:
    catalog = tomllib.loads(corpus.read_text(encoding="utf-8"))
    pairs = catalog.get("regression_pair")
    require(isinstance(pairs, list) and bool(pairs), "no regression pairs")
    seen: set[str] = set()
    results = []
    pins: set[tuple[str, str]] = set()
    for pair in pairs:
        validate_pair(pair)
        name = pair["name"]
        require(name not in seen, "duplicate project")
        seen.add(name)
        pin = (pair["url"].lower(), pair["parent"])
        require(pin not in pins, "duplicate upstream regression")
        pins.add(pin)
        try:
            results.append(replay(corpus.parent / "regressions" / name, pair, checkouts))
        except ComparisonError as exc:
            raise ComparisonError(f"{name}: {exc}") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(
                f"{name}: could not read the requested evidence or Git objects"
            ) from exc
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc
    missing = sorted(RUNNERS.keys() - {item["ecosystem"] for item in results})
    require(not missing, f"missing regression pairs for {', '.join(missing)}")
    folders = {path.name for path in (corpus.parent / "regressions").iterdir() if path.is_dir()}
    require(folders == seen, "unlisted regression evidence directory")
    return {"pairs": results, "checkouts_verified": checkouts is not None}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument(
        "--checkouts", type=Path, help="Also verify Git objects under DIR/<name> without fetching."
    )
    args = parser.parse_args()
    result: dict[str, Any] = {
        "schema_version": "sdetkit.field_regressions.v1",
        "scope": "archived_reports",
        "release_authorized": False,
    }
    try:
        result.update(check(args.corpus, args.checkouts), status="VERIFIED")
    except ComparisonError as exc:
        result.update(
            status="FAILED",
            reason=str(exc),
            next_action="Inspect the JUnit comparison against both recorded outcomes.",
        )
    except (ValueError, OSError) as exc:
        result.update(
            status="INCOMPLETE",
            reason=str(exc)
            if isinstance(exc, ValueError)
            else "Cannot read the catalog or reports.",
            next_action="Check the pinned sources and restore the reviewed reports before replay.",
        )
    print(json.dumps(result, sort_keys=True, indent=2))
    return {"VERIFIED": 0, "FAILED": 1, "INCOMPLETE": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
