from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .bools import coerce_bool

_TEMPLATE_SPECS: dict[str, dict[str, Any]] = {
    "gitlab": {
        "path": "templates/ci/gitlab/gitlab-advanced-reference.yml",
        "markers": [
            "bash scripts/bootstrap.sh",
            ". .venv/bin/activate",
            "python -m sdetkit",
            "CI_COMMIT_REF_SLUG",
        ],
    },
    "jenkins": {
        "path": "templates/ci/jenkins/jenkins-advanced-reference.Jenkinsfile",
        "markers": [
            "bash scripts/bootstrap.sh",
            ". .venv/bin/activate",
            "pytest -q",
            "security.sh",
            "PYTHON_VERSION",
        ],
    },
    "tekton": {
        "path": "templates/ci/tekton/tekton-self-hosted-reference.yaml",
        "markers": [
            "bash scripts/bootstrap.sh",
            ". .venv/bin/activate",
            "bash ci.sh",
            "bash security.sh",
            "$(params.branch)",
        ],
    },
}


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _validate_templates(root: Path) -> dict[str, Any]:
    missing: list[str] = []
    checked: list[dict[str, Any]] = []

    for template_id in sorted(_TEMPLATE_SPECS):
        spec = _TEMPLATE_SPECS[template_id]
        rel = str(spec["path"])
        # templates/ci is the documented place; a repository that keeps its reference
        # templates under examples/ci (as sdetkit's own does) is checked there.
        candidate_paths = [rel, rel.replace("templates/ci/", "examples/ci/", 1)]
        p = next((root / c for c in candidate_paths if (root / c).exists()), None)

        if p is None:
            missing.append(rel)
            checked.append(
                {
                    "id": template_id,
                    "path": rel,
                    "ok": False,
                    "errors": [f"missing file: {rel}"],
                }
            )
            continue

        rel = p.relative_to(root).as_posix()

        content = _read_text(p)
        errors: list[str] = []
        for marker in spec.get("markers", []):
            if marker not in content:
                errors.append(f"missing marker: {marker}")

        checked.append(
            {
                "id": template_id,
                "path": rel,
                "ok": not errors,
                "errors": errors,
            }
        )

    ok = (not missing) and all(item.get("ok") is True for item in checked)
    return {
        "ok": ok,
        "root": str(root),
        "missing": missing,
        "checked": checked,
    }


def _write_out_file(path: Path, text: str) -> bool:
    """Write the `--out` file, creating missing parent folders.

    On failure, say why on stderr and return False.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"ci: cannot write --out: {exc}\n")
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ci")
    sub = parser.add_subparsers(dest="cmd", required=True)

    vt = sub.add_parser("validate-templates")
    vt.add_argument("--root", default=".", help="Repo root to validate (default: .)")
    vt.add_argument("--format", choices=["text", "json"], default="text")
    vt.add_argument("--strict", action="store_true")
    vt.add_argument("--out", default=None)

    ns = parser.parse_args(list(argv) if argv is not None else None)

    if ns.cmd == "validate-templates":
        root = Path(ns.root).resolve()
        data = _validate_templates(root)
        ok = coerce_bool(data.get("ok"), default=False)

        if ns.format == "json":
            output = json.dumps(data, sort_keys=True) + "\n"
        else:
            lines = [f"ci template validation: {'PASS' if ok else 'FAIL'}"]
            for item in data.get("checked", []):
                tid = item.get("id")
                path = item.get("path")
                status = "PASS" if item.get("ok") else "FAIL"
                lines.append(f"- {tid}: {status} ({path})")
                for err in item.get("errors", []):
                    lines.append(f"  - {err}")
            if data.get("missing"):
                lines.append("missing:")
                for m in data["missing"]:
                    lines.append(f"- {m}")
            output = "\n".join(lines) + "\n"

        if ns.out and not _write_out_file(Path(ns.out), output):
            return 2

        sys.stdout.write(output)

        if ok:
            return 0
        return 2 if ns.strict else 0

    return 2
