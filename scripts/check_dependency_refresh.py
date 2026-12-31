"""Verify Dependabot's requested Python versions after exporting the lock.

Run with Python 3.12 before installing project dependencies. The original request
is taken from Git, never the PR title or a previous refresh's final diff.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

EXPORT = re.compile(r"locks/[a-z-]+\.txt")
SOURCE = re.compile(r"pyproject\.toml|requirements(?:-[a-z]+)?\.txt|constraints-ci\.txt")
PIN = re.compile(r"([\w.-]+)(\[[\w.,-]+\])?\s*==\s*([\w.+!-]+)\s*(;.*)?", re.ASCII)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "--no-replace-objects", *args], check=True, capture_output=True, text=True
    ).stdout


def changed(revs: str) -> set[str]:
    return set(git("diff", "--no-renames", "--name-only", "-z", revs).split("\0")) - {""}


def kind(paths: set[str]) -> str:
    python = {
        p
        for p in paths
        if SOURCE.fullmatch(p) or EXPORT.fullmatch(p) or p in {"uv.lock", ".pre-commit-config.yaml"}
    }
    if not python:
        return "other"
    if python != paths:
        raise ValueError("mixed dependency and unrelated edits require manual review")
    return "python"


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(text: str, path: str) -> set[tuple[str, str, str, str]]:
    result = set()
    for line in text.splitlines():
        entry = line.strip().removesuffix("\\").rstrip()
        if not entry or entry.startswith(("#", "--hash=sha256:")):
            continue
        match = PIN.fullmatch(entry)
        if not match:
            raise ValueError(f"{path}: unsupported generated requirement")
        name, extras, version, marker = match.groups("")
        result.add((normalize(name), version, extras, marker))
    return result


def versions(text: str) -> set[tuple[str, str]]:
    packages = tomllib.loads(text)["package"]
    return {(normalize(p["name"]), p["version"]) for p in packages if "version" in p}


def requirements(path: str, text: str) -> set[tuple[str, str]]:
    """Keep the group with the requirement. A different extra is not a substitute."""
    if path != "pyproject.toml":
        return {("", spec) for line in text.splitlines() if (spec := line.split("#")[0].strip())}
    data = tomllib.loads(text)
    project = data.get("project", {})
    groups = {
        "project": project.get("dependencies", []),
        "build-system": data.get("build-system", {}).get("requires", []),
    }
    for prefix, entries in (
        ("extra", project.get("optional-dependencies", {})),
        ("group", data.get("dependency-groups", {})),
    ):
        for group, specs in entries.items():
            groups[f"{prefix}.{group}"] = specs
    return {
        (group, spec.strip())
        for group, specs in groups.items()
        for spec in specs
        if isinstance(spec, str)
    }


def source_targets(rev: str, path: str) -> set[tuple[str, str]]:
    before = git("show", f"{rev}^:{path}") if git("ls-tree", f"{rev}^", "--", path) else ""
    added = requirements(path, git("show", f"{rev}:{path}")) - requirements(path, before)
    current = requirements(path, Path(path).read_text(encoding="utf-8"))
    if not added or not added <= current:
        raise ValueError(f"{path}: missing or ambiguous source requirement")
    targets = set()
    for _, spec in added:
        if pin := PIN.fullmatch(spec):
            targets.add((normalize(pin[1]), pin[3]))
        elif "==" in spec.partition(";")[0]:
            # An exact version hidden in unsupported syntax cannot be treated as a minimum.
            raise ValueError(f"{path}: unsupported exact constraint requires manual review")
    return targets


def verify_targets(
    rev: str, paths: set[str], locked: set[tuple[str, str]], *, project_checked: bool
) -> None:
    targets: set[tuple[str, str]] = set()
    missing = []
    for name in sorted(paths):
        if SOURCE.fullmatch(name):
            # A raised minimum can already be satisfied. Exact pins must be in uv.lock.
            targets.update(source_targets(rev, name))
        elif EXPORT.fullmatch(name):
            before = (
                pins(git("show", f"{rev}^:{name}"), name)
                if git("ls-tree", f"{rev}^", "--", name)
                else set()
            )
            requested = pins(git("show", f"{rev}:{name}"), name) - before
            if not requested:
                raise ValueError(f"{name}: no new exact pins to verify")
            actual = pins(Path(name).read_text(encoding="utf-8"), name)
            targets.update((pkg, version) for pkg, version, _, _ in requested)
            for pkg, version, extras, marker in sorted(requested - actual):
                missing.append(f"{name}: {pkg}{extras}=={version} {marker}".rstrip())
        elif name == "uv.lock":
            targets.update(
                versions(git("show", f"{rev}:uv.lock")) - versions(git("show", f"{rev}^:uv.lock"))
            )
    if not targets and not any(SOURCE.fullmatch(p) for p in paths):
        # A later lock-only commit with no version delta is acceptable only
        # for a verified project change. CI also runs uv lock --check.
        if project_checked and paths == {"uv.lock"} and root_metadata_refresh(rev):
            return
        raise ValueError("no verifiable Python upgrade")
    missing.extend(f"uv.lock: {pkg}=={ver}" for pkg, ver in sorted(targets - locked))
    if missing:
        raise ValueError(f"{len(missing)} missing targets: " + ", ".join(missing[:10]))


def root_metadata_refresh(rev: str) -> bool:
    """A raised minimum already satisfied by the lock can change only requires-dist."""

    def split(text: str) -> tuple[dict, list]:
        lock = tomllib.loads(text)
        roots = [item for item in lock["package"] if item.get("source") == {"editable": "."}]
        if len(roots) != 1:
            raise ValueError("expected one editable project in uv.lock")
        return lock, roots[0]["metadata"].pop("requires-dist")

    before, old = split(git("show", f"{rev}^:uv.lock"))
    after, new = split(git("show", f"{rev}:uv.lock"))
    _, current = split(Path("uv.lock").read_text(encoding="utf-8"))
    # Later merges may update independent requirements. Keep each changed
    # requirement and ensure the superseded constraints did not return.
    added = [spec for spec in new if spec not in old]
    removed = [spec for spec in old if spec not in new]
    return (
        before == after
        and bool(added)
        and all(spec in current for spec in added)
        and all(spec not in current for spec in removed)
    )


def verify(base: str, head: str, classify: bool) -> str:
    if not all(re.fullmatch("[0-9a-f]{40}", rev) for rev in (base, head)):
        raise ValueError("expected full base and head commit IDs")
    if git("rev-parse", "HEAD").strip() != head:
        raise ValueError("stale checkout")
    commits = git(
        "rev-list", "--reverse", "--first-parent", "--no-merges", f"{base}..{head}"
    ).split()
    if not commits:
        raise ValueError("no original request in branch history")
    current = changed(f"{base}...{head}")
    if not current:
        raise ValueError("empty update after refresh")
    # Skip merges from main. A second synchronize event must still validate
    # every proposed upgrade, including ones no longer in the final diff.
    requests = {rev: changed(f"{rev}^..{rev}") for rev in commits}
    category = kind(current.union(*requests.values()))
    if classify:
        return category
    if category != "python":
        raise ValueError("no Python request")
    locked = versions(Path("uv.lock").read_text(encoding="utf-8"))
    project_checked = False
    for rev, paths in requests.items():
        verify_targets(rev, paths, locked, project_checked=project_checked)
        project_checked |= "pyproject.toml" in paths
    return category


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("--classify", action="store_true")
    args = parser.parse_args()
    try:
        print(verify(args.base, args.head, args.classify))
    except (
        ValueError,
        OSError,
        KeyError,
        AttributeError,
        TypeError,
        subprocess.CalledProcessError,
    ) as exc:
        detail = (
            str(exc) if type(exc) is ValueError else "cannot read the request, lock or revision"
        )
        print(
            f"Dependency refresh blocked: {detail}. Resolve the requested versions and run make lock.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
