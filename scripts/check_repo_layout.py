"""Repository layout invariants for sdetkit's own checkout.

ci.sh, quality.sh, security.sh and `sdetkit doctor --repo` run it from the repository root:

    python scripts/check_repo_layout.py [--root PATH]

It fails when a retired root file comes back, when a reference CI template is missing, and when
the entries git tracks at the root differ from ROOT_ALLOWLIST. A new root entry needs a line
there with the reason it cannot live in a folder.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# Every entry tracked at the repository root, and why it is there and not in a folder.
ROOT_ALLOWLIST: dict[str, str] = {
    ".dockerignore": "Docker reads it only at the build-context root (Dockerfile.runtime).",
    ".editorconfig": "Editors read it from the root.",
    ".gitattributes": "Git's line-ending rules for the whole checkout.",
    ".github": "GitHub reads workflows, Dependabot settings and issue templates only here.",
    ".gitignore": "Git's ignore rules for the whole checkout.",
    ".pre-commit-config.yaml": "pre-commit reads it from the root; doctor --repo requires it.",
    ".pre-commit-hooks.yaml": "The published pre-commit hooks; pre-commit reads it at the root.",
    "AGENTS.md": "Coding agents read their rules from the root.",
    "CHANGELOG.md": "PyPI's Changelog link points here; readiness reads it at the root.",
    "CODE_OF_CONDUCT.md": "GitHub community file; doctor and readiness look for it at the root.",
    "CONTRIBUTING.md": "GitHub links it on new issues and pull requests; readiness checks it.",
    "Dockerfile.runtime": "The documented adopter image: docker build -f Dockerfile.runtime .",
    "LICENSE": "The license; pyproject.toml ships it as license-files.",
    "Makefile": "make lock, make gate-fast and the other developer entry points.",
    "PRODUCT_PLAN.md": "The plan and work queue that AGENTS.md sends every session to.",
    "QUALITY_PLAYBOOK.md": "sdetkit readiness reads its quality gate policy at the root.",
    "README.md": "The GitHub and PyPI front page.",
    "RELEASE.md": "sdetkit readiness reads its release checklist at the root.",
    "ROADMAP.md": "Existing roadmap links point here for the work queue in PRODUCT_PLAN.md.",
    "SECURITY.md": "GitHub's security policy; readiness and doctor look for it at the root.",
    "SUPPORT.md": "GitHub community file linked from new issues; readiness checks it.",
    "WORKFLOW.md": "A pointer to the operator workflow, kept for old links.",
    "action.yml": "The published GitHub Action (uses: sherif69-sa/DevS69-sdetkit@<tag>).",
    "ci.sh": "Runner ci.yml calls; doctor --repo requires it, the Tekton template runs it.",
    "constraints-ci.txt": "Exact pins that make lock holds uv.lock to; Dependabot updates them.",
    "docs": "The documentation site source that mkdocs.yml builds.",
    "examples": "Adopter samples, the reference CI templates and the adoption fixture.",
    "locks": "Hash-checked install sets every workflow and Dockerfile.runtime install from.",
    "mkdocs.yml": "MkDocs reads its configuration from the root (pages.yml).",
    "pyproject.toml": "Packaging and tool configuration.",
    "quality.sh": "Runner ci.yml and the release workflows call; doctor --repo requires it.",
    "requirements-docs.txt": "Docs pins that pip-audit scans; a dependency group mirrors them.",
    "requirements-test.txt": "Test pins that pip-audit scans; a dependency group mirrors them.",
    "scripts": "Maintainer scripts that CI, make and the root runners call.",
    "security.sh": "Security runner; doctor --repo requires it, the Tekton template runs it.",
    "src": "The sdetkit package (setuptools package-dir).",
    "tests": "The test suite (pytest testpaths), with its fixtures, goldens and fuzz corpus.",
    "tools": "sdetkit reads its security allowlist and the ops workflow templates from here.",
    "uv.lock": "uv reads the lock at the root; locks/ is exported from it.",
    "verify-change": "The published verify-change action (uses: .../verify-change@main).",
}

# Files that once sat at the root and must not come back.
LEGACY_ROOT = (
    ".gitlab-ci.cycle66-advanced-reference.yml",
    ".jenkins.cycle67-advanced-reference.Jenkinsfile",
    ".tekton.cycle68-self-hosted-reference.yaml",
)

# The reference CI templates `sdetkit ci validate-templates` checks in this repository.
REQUIRED_TEMPLATES = (
    "examples/ci/gitlab/gitlab-advanced-reference.yml",
    "examples/ci/jenkins/jenkins-advanced-reference.Jenkinsfile",
    "examples/ci/tekton/tekton-self-hosted-reference.yaml",
)


def tracked_root_entries(root: Path) -> set[str] | None:
    """The first path part of every file git tracks under root, or None without git."""

    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    paths = proc.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return {path.split("/", 1)[0] for path in paths if path}


def root_violations(tracked: set[str]) -> list[str]:
    bad = [
        f"not on the root allowlist: {name} (move it into a folder, or add it to "
        "ROOT_ALLOWLIST in scripts/check_repo_layout.py with the reason it lives at the root)"
        for name in sorted(tracked - ROOT_ALLOWLIST.keys())
    ]
    bad.extend(
        f"on the root allowlist but not tracked: {name} (remove it from ROOT_ALLOWLIST)"
        for name in sorted(ROOT_ALLOWLIST.keys() - tracked)
    )
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: the checkout this script is in)",
    )
    root = parser.parse_args(argv).root

    bad = [f"forbidden: {p}" for p in LEGACY_ROOT if (root / p).exists()]
    bad.extend(f"missing: {p}" for p in REQUIRED_TEMPLATES if not (root / p).exists())

    tracked = tracked_root_entries(root)
    if tracked is None:
        print("note: git ls-files is unavailable here, so the root allowlist was not checked")
    else:
        bad.extend(root_violations(tracked))

    if bad:
        # One line per violation, each naming its entry: doctor --repo (which gate fast runs)
        # keeps only the first line as its evidence.
        sys.stderr.write("".join(f"Repo layout invariant violation: {item}\n" for item in bad))
        return 1
    print("ok: repo layout invariants hold")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
