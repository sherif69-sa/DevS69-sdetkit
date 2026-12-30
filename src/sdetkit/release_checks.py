"""A release review is a record of observations, never permission to publish."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from importlib.resources import files
from pathlib import Path
from typing import Any

from .security import SecurityError, safe_path
from .utils.atomicio import canonical_json_dumps

_REVIEW = "sdetkit.release_review.v1"
_EXIT = {"COMPLETE": 0, "REVIEW": 1, "BLOCKED": 2, "INCOMPLETE": 2}


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--init", action="store_true", help="Print a blank JSON review for --revision"
    )
    actions.add_argument("--review", metavar="FILE", help="Check a review and its local evidence")
    parser.add_argument(
        "--revision", help="Expected full Git commit ID, required for --init or --review"
    )
    parser.add_argument(
        "--format",
        choices=["text", "md", "json", "html"],
        default="text",
        help="Use html to generate an offline review form. --init always emits JSON.",
    )


def _template(catalog: dict[str, Any], revision: str) -> dict[str, Any]:
    return {
        "schema_version": _REVIEW,
        "revision": revision,
        "catalog_sha256": catalog["catalog_sha256"],
        "checks": [
            {
                "id": group["id"],
                "steps": len(group["checks"]),
                "completed": [],
                "status": "not_run",
                "note": "",
                "evidence": "",
                "sha256": "",
            }
            for group in catalog["groups"]
        ],
    }


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("duplicate JSON field")
        record[key] = value
    return record


def _evidence(root: Path, row: dict[str, Any], steps: int) -> str:
    if "steps" in row and (type(row["steps"]) is not int or row["steps"] != steps):
        return "step count differs from the catalog"
    completed = row.get("completed")
    if not isinstance(completed, list) or not all(type(i) is int for i in completed):
        return "expected a list of completed step numbers"
    if sorted(completed) != list(range(steps)):
        return "record each procedure exactly once before passing"
    name = row.get("evidence")
    if not isinstance(name, str) or not name.strip() or "\\" in name or ":" in name:
        return "provide an evidence file relative to the review"
    try:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            return "evidence must be inside the review folder"
        path = safe_path(root, name)
        if not path.is_file() or not path.stat().st_size:
            return "missing or empty evidence file"
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except (SecurityError, OSError, RuntimeError, ValueError):
        return "evidence cannot be read inside the review folder"
    if digest != row.get("sha256"):
        return "evidence digest changed"
    return ""


def _validate(path: Path, template: dict[str, Any], review: Any) -> dict[str, Any]:
    if not isinstance(review, dict) or not isinstance(review.get("checks"), list):
        raise ValueError("expected a review with a checks list")
    for field in ("schema_version", "revision", "catalog_sha256"):
        if review.get(field) != template[field]:
            raise ValueError(f"wrong or stale {field}")
    expected = {row["id"]: row["steps"] for row in template["checks"]}
    statuses: Counter[str] = Counter()
    reasons = []
    for row in review["checks"]:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or key not in expected:
            raise ValueError("unknown or repeated check ID")
        steps = expected.pop(key)
        status = row.get("status")
        if status not in ("pass", "fail", "review", "not_run"):
            raise ValueError(f"{key}: invalid status")
        statuses[status] += 1
        if status != "pass":
            reasons.append(f"{key}: {status}")
            continue
        if not isinstance(row.get("note"), str) or not row["note"].strip():
            problem = "explain what was observed"
        else:
            problem = _evidence(path.parent, row, steps)
        if problem:
            statuses["pass"] -= 1
            statuses["not_run"] += 1
            reasons.append(f"{key}: {problem}")
    for key in expected:
        reasons.append(f"{key}: missing check")
        statuses["not_run"] += 1
    status = "COMPLETE"
    if statuses["fail"]:
        status = "BLOCKED"
    elif statuses["not_run"]:
        status = "INCOMPLETE"
    elif statuses["review"]:
        status = "REVIEW"
    return {
        "status": status,
        "revision": template["revision"],
        "counts": dict(statuses),
        "catalog_sha256": template["catalog_sha256"],
        "reasons": reasons,
    }


def _render(catalog: dict[str, Any], markdown: bool) -> str:
    lines = [
        "# Release checks" if markdown else "Release checks",
        "",
        "Review each procedure and record the evidence. Commands are examples for a trusted checkout.",
        "",
    ]
    for group in catalog["groups"]:
        lines += [("## " if markdown else "") + group["title"], "", group["purpose"], ""]
        lines += [("- [ ] " if markdown else "- ") + item for item in group["checks"]]
        lines += [
            "",
            "Evidence to keep",
            group["evidence"],
            "",
            "If the check fails",
            group["fix"],
            "",
        ]
        if group["commands"]:
            lines += (
                (["~~~bash"] if markdown else [])
                + group["commands"]
                + (["~~~"] if markdown else [])
                + [""]
            )
    return "\n".join(lines)


def catalog_data() -> dict[str, Any]:
    raw = files("sdetkit").joinpath("data/release_checks.v1.json").read_bytes()
    catalog: dict[str, Any] = json.loads(raw)
    catalog["catalog_sha256"] = hashlib.sha256(raw).hexdigest()
    return catalog


def read_review(path: Path, revision: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision):
        raise ValueError("expected the full lowercase commit ID")
    review = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    result = _validate(path, _template(catalog_data(), revision), review)
    return result, {row["id"]: row for row in review["checks"]}


def run(args: argparse.Namespace) -> int:
    catalog = catalog_data()
    if not args.init and args.review is None:
        if args.format == "html":
            page = files("sdetkit").joinpath("data/release_review.html").read_text(encoding="utf-8")
            data = json.dumps(catalog, ensure_ascii=True).replace("<", "\\u003c")
            print(
                page.replace("__CATALOG_HASH__", catalog["catalog_sha256"]).replace(
                    "__CATALOG_JSON__", data
                )
            )
            return 0
        print(
            canonical_json_dumps(catalog).rstrip()
            if args.format == "json"
            else _render(catalog, args.format == "md")
        )
        return 0
    try:
        if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", args.revision or ""):
            raise ValueError("provide --revision with the full lowercase commit ID")
        template = _template(catalog, args.revision)
        if args.init:
            print(json.dumps(template, indent=2))
            return 0
        if args.format == "html":
            raise ValueError(
                "omit --review to generate the HTML form, then import the saved JSON in the browser"
            )
        if not args.review.strip():
            raise ValueError("provide a review file")
        result, _ = read_review(
            safe_path(Path.cwd(), args.review, allow_absolute=True), args.revision
        )
    except (OSError, SecurityError, ValueError, RecursionError, RuntimeError) as exc:
        result = {"status": "INCOMPLETE", "reasons": [str(exc)]}
    if args.format == "json" or args.init:
        print(canonical_json_dumps(result).rstrip())
    else:
        print(("## " if args.format == "md" else "") + "Review record: " + result["status"])
        print("This checks the record and file digests. A maintainer must assess the evidence.")
        for reason in result["reasons"]:
            print("- " + reason)
    return _EXIT[result["status"]]
