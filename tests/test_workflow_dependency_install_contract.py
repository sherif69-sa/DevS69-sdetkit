"""Workflows, Dockerfile.runtime and scripts install dependencies from the hash-checked sets in locks/.

Each set is a `uv export` of uv.lock (scripts/export_locked_requirements.py), so pip checks
the hash of every file it downloads, and the project itself installs with `--no-deps`. These
are the forms OpenSSF Scorecard's Pinned-Dependencies check accepts.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
LOCKS = ROOT / "locks"

# Reference/example workflows demonstrate third-party project behavior rather than
# this repository's active dependency contract.
_REFERENCE_WORKFLOW_PARTS = ("advanced-github-actions-reference",)

# The release qualification jobs install the built wheel into a clean-room venv the way a
# user would: its requirements resolve from PyPI within constraints-ci.txt.
_CLEAN_ROOM_VENVS = (
    '"$RUNNER_TEMP/release-venv/bin/python" -m pip install',
    '"$RUNNER_TEMP/release-candidate-venv/bin/python" -m pip install',
)


def _active_workflows() -> list[Path]:
    paths = sorted(WORKFLOW_DIR.glob("*.yml")) + sorted(WORKFLOW_DIR.glob("*.yaml"))
    return [p for p in paths if not any(part in p.name for part in _REFERENCE_WORKFLOW_PARTS)]


def _pip_install_commands(path: Path) -> Iterator[tuple[int, str]]:
    """Each `pip install` command in the file, continuation lines joined, `&&` lists split."""
    pending = ""
    start = 0
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("run: "):
            stripped = stripped[len("run: ") :]
        if stripped.startswith("RUN "):
            stripped = stripped[len("RUN ") :]
        if not pending:
            start = line_no
        if stripped.endswith("\\"):
            pending += stripped[:-1].strip() + " "
            continue
        logical, pending = pending + stripped, ""
        for command in logical.split("&&"):
            if "pip install" in command:
                yield start, command.strip()


# The plan builds this project's wheel at runtime. test_field_corpus verifies the
# producer of this single-wheel hash pin and proves pip rejects substituted bytes.
_CORPUS_INSTALL = (
    "python -m pip install --require-hashes --no-deps --force-reinstall --no-index "
    '-r "$RUNNER_TEMP/corpus-requirements.txt"'
)


def _problem(command: str, *, path: Path | None = None) -> str | None:
    """Why this install is not hash-checked, or None when it is."""
    if command.startswith(_CLEAN_ROOM_VENVS):
        return None
    args = shlex.split(command)
    args = args[args.index("install") + 1 :]
    if "--require-hashes" in args:
        if path == WORKFLOW_DIR / "field-corpus.yml" and command == _CORPUS_INSTALL:
            return None
        if "-r" not in args:
            return "--require-hashes without a locks/ requirements file"
        locked = args[args.index("-r") + 1]
        if not re.fullmatch(r"locks/[a-z-]+\.txt", locked) or not (ROOT / locked).is_file():
            return f"{locked} is not a set in locks/"
        return None
    targets = [token for token in args if not token.startswith("-")]
    local = targets and all(t == "." or t.endswith(".whl") for t in targets)
    if "--no-deps" in args and local:
        return None
    return (
        "not hash-checked: install from locks/ with --require-hashes, or the project with --no-deps"
    )


def _offenders(paths: list[Path]) -> list[str]:
    found = []
    for path in paths:
        for line_no, command in _pip_install_commands(path):
            problem = _problem(command, path=path)
            if problem:
                found.append(
                    f"{path.relative_to(ROOT).as_posix()}:{line_no}: {command} ({problem})"
                )
    return found


def test_workflow_installs_are_hash_checked() -> None:
    offenders = _offenders(_active_workflows())

    assert not offenders, (
        "Workflows install dependencies with `python -m pip install --require-hashes -r "
        "locks/<set>.txt` and the project with `python -m pip install --no-deps "
        "--no-build-isolation -e .`. Offending installs:\n" + "\n".join(offenders)
    )


def test_dockerfile_and_script_installs_are_hash_checked() -> None:
    paths = [ROOT / "Dockerfile.runtime", *sorted(ROOT.glob("scripts/*.sh"))]
    offenders = _offenders(paths)

    assert not offenders, "Offending installs:\n" + "\n".join(offenders)


def test_the_rule_rejects_unchecked_installs() -> None:
    assert _problem("python -m pip install --require-hashes -r locks/runtime.txt") is None
    assert _problem("python -m pip install --no-deps --no-build-isolation -e .") is None
    assert _problem("python -m pip install --no-cache-dir --no-deps /tmp/wheels/*.whl") is None
    assert _problem("python -m pip install -c constraints-ci.txt -e .")
    assert _problem("python -m pip install --no-deps requests")
    assert _problem("python -m pip install --require-hashes -r requirements.txt")
    assert _problem("python -m pip install --require-hashes -r locks/no-such-set.txt")


def test_only_the_corpus_can_install_its_generated_wheel_pin() -> None:
    corpus = WORKFLOW_DIR / "field-corpus.yml"
    assert _problem(_CORPUS_INSTALL, path=corpus) is None
    assert _problem(_CORPUS_INSTALL, path=WORKFLOW_DIR / "ci.yml")
    assert _problem(_CORPUS_INSTALL.replace("corpus-requirements", "other"), path=corpus)
    for flag in ("--require-hashes", "--no-deps", "--force-reinstall", "--no-index"):
        assert _problem(_CORPUS_INSTALL.replace(f"{flag} ", ""), path=corpus)


def test_workflows_do_not_hard_code_tool_versions() -> None:
    offenders: list[str] = []

    for path in _active_workflows():
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            if re.search(r"(pre-commit|pip-audit|cyclonedx-bom|uv|mutmut)==\d", line):
                offenders.append(f"{path.name}:{line_no}: {line.strip()}")

    assert not offenders, (
        "Workflows install their tools from locks/ (pinned in requirements*.txt or "
        "constraints-ci.txt, locked in uv.lock), not with versions of their own:\n"
        + "\n".join(offenders)
    )


def test_active_workflows_that_run_repo_code_install_repo_dependencies() -> None:
    repo_code_markers = (
        "python -m sdetkit",
        "PYTHONPATH=src python -m sdetkit",
        "python scripts/",
        "python tools/",
        "bash quality.sh",
        "bash premium-gate.sh",
        "bash scripts/",
        "make ",
        "sdetkit ",
    )
    locked_install = "python -m pip install --require-hashes -r locks/"
    stdlib_only_markers = (
        "Path('pyproject.toml')",
        'Path("pyproject.toml")',
        "grep -Eq",
        "version=$(python - <<'PY'",
    )
    offenders: list[str] = []

    for workflow_path in _active_workflows():
        text = workflow_path.read_text(encoding="utf-8")
        if "setup-python" not in text:
            continue
        if any(marker in text for marker in stdlib_only_markers):
            continue
        if not any(marker in text for marker in repo_code_markers):
            continue
        if locked_install in text:
            continue

        offenders.append(str(workflow_path))

    assert not offenders, (
        "Active workflows that run repo-owned Python, shell, Make, or CLI commands "
        "after setup-python must install repo dependencies from locks/:\n" + "\n".join(offenders)
    )
