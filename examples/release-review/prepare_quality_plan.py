"""Write a new, digest-bound plan from a reviewer's own labeled controls."""

import argparse
import hashlib
import json
import re
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="Full candidate commit")
    parser.add_argument("--candidate", required=True, type=Path, help="Verifier head XML")
    parser.add_argument(
        "--valid", required=True, type=Path, help="Alternative valid implementation XML"
    )
    parser.add_argument(
        "--defective", required=True, type=Path, help="Known defective implementation XML"
    )
    parser.add_argument("--id", required=True, help="Requirement ID, for example CART-1")
    parser.add_argument("--behavior", required=True, help="Observable behavior under review")
    parser.add_argument(
        "--test", required=True, action="append", help="Exact JUnit ID, repeat for each mapped test"
    )
    parser.add_argument(
        "--out", required=True, type=Path, help="New JSON file beside or above all evidence"
    )
    args = parser.parse_args()
    root = args.out.resolve().parent

    def ref(path: Path) -> dict[str, str]:
        actual = path.resolve(strict=True)
        if not actual.is_relative_to(root) or not actual.is_file() or not actual.stat().st_size:
            parser.error("Choose a nonempty report in the output directory or a subdirectory.")
        with actual.open("rb") as content:
            digest = hashlib.file_digest(content, "sha256").hexdigest()
        return {"path": actual.relative_to(root).as_posix(), "sha256": digest}

    if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", args.revision):
        parser.error("Use the full lowercase commit ID.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", args.id) or not args.behavior.strip():
        parser.error("Provide a short ID and a clear behavior.")
    if not all(t.strip() == t and t for t in args.test) or len(set(args.test)) != len(args.test):
        parser.error("Use distinct nonempty test IDs.")
    if len({p.resolve() for p in (args.candidate, args.valid, args.defective)}) != 3:
        parser.error("Use three separate reports.")
    record = {
        "schema_version": "sdetkit.quality_plan.v1",
        "revision": args.revision,
        "candidate": ref(args.candidate),
        "requirements": [
            {
                "id": args.id,
                "behavior": args.behavior,
                "tests": args.test,
                "valid": ref(args.valid),
                "defective": ref(args.defective),
            }
        ],
        "findings": [],
    }
    try:
        with args.out.open("x", encoding="utf-8", newline="\n") as output:
            json.dump(record, output, indent=2)
            output.write("\n")
    except FileExistsError:
        parser.error("A file already exists at this destination. Choose a new plan name.")
    print(
        "Plan created. Verify the labels and add any other requirements and review findings before evaluation."
    )


if __name__ == "__main__":
    main()
