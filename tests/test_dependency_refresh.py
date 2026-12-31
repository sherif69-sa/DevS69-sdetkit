"""A dependency refresh must retain the original proposal, including on a later CI run."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_dependency_refresh.py"
EXPORT = "locks/cyclonedx-bom.txt"
OLD = "webcolors==25.10.0"
NEW = "webcolors==26.12.0"
REFRESH = "chore(deps): refresh uv.lock, locks/ and pinned tool revisions"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _write(repo: Path, name: str, content: str) -> None:
    (repo / name).write_text(content + "\n", encoding="utf-8")


def _lock(repo: Path, *pins: str) -> None:
    packages = []
    for pin in pins:
        name, version = pin.split("==")
        packages.append(f'[[package]]\nname = "{name}"\nversion = "{version}"')
    _write(repo, "uv.lock", "\n".join(packages))


@pytest.fixture
def base(tmp_path: Path) -> str:
    _git(tmp_path, "init", "-q")
    (tmp_path / "locks").mkdir()
    _write(tmp_path, EXPORT, OLD)
    _write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["webcolors>=25.0,<27"]')
    _lock(tmp_path, OLD)
    return _commit(tmp_path, "base")


def _check(repo: Path, base: str, head: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), base, head, *args],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )


def test_refresh_must_keep_the_export_and_resolved_version(tmp_path: Path, base: str) -> None:
    _write(tmp_path, EXPORT, NEW)
    head = _commit(tmp_path, "bump webcolors")
    classified = _check(tmp_path, base, head, "--classify")
    assert classified.returncode == 0 and classified.stdout.strip() == "python"
    missing = _check(tmp_path, base, head)
    assert missing.returncode != 0 and NEW in missing.stderr and "uv.lock" in missing.stderr
    _write(tmp_path, EXPORT, OLD)
    erased = _check(tmp_path, base, head)
    assert erased.returncode != 0 and NEW in erased.stderr and EXPORT in erased.stderr
    refreshed = _commit(tmp_path, REFRESH)
    assert _check(tmp_path, base, refreshed, "--classify").returncode != 0


@pytest.mark.parametrize("survives", [True, False])
def test_group_after_refresh_and_a_merge_from_main(
    tmp_path: Path, base: str, survives: bool
) -> None:
    _write(tmp_path, EXPORT, NEW)
    _write(tmp_path, "constraints-ci.txt", "docutils==0.23.2")
    _commit(tmp_path, "update both dependencies")
    _lock(tmp_path, NEW if survives else OLD, "docutils==0.23.2")
    if not survives:
        _write(tmp_path, EXPORT, OLD)
    refreshed = _commit(tmp_path, REFRESH)
    _git(tmp_path, "checkout", "-q", "--detach", base)
    _write(tmp_path, "README.md", "unrelated main change")
    main = _commit(tmp_path, "advance main")
    _git(tmp_path, "checkout", "-q", "--detach", refreshed)
    _git(tmp_path, "merge", "--no-ff", "-qm", "merge main", main)
    for target, head in ((main, _git(tmp_path, "rev-parse", "HEAD")), (base, refreshed)):
        _git(tmp_path, "checkout", "-q", "--detach", head)
        result = _check(tmp_path, target, head)
        if survives:
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0 and NEW in result.stderr


@pytest.mark.parametrize("alteration", ["none", "marker", "file"])
def test_pin_identity_includes_export_and_marker(
    tmp_path: Path, base: str, alteration: str
) -> None:
    marker = " ; python_full_version < '3.13'"
    _write(tmp_path, EXPORT, OLD + "\nExample_Pkg==2.0" + marker)
    head = _commit(tmp_path, "add a conditional package")
    _lock(tmp_path, OLD, "example-pkg==2.0")
    pin = "example-pkg==2.0" + marker
    if alteration == "marker":
        pin = pin.replace("3.13", "3.12")
    if alteration == "file":
        _write(tmp_path, EXPORT, OLD)
        _write(tmp_path, "locks/runtime.txt", pin)
    else:
        _write(tmp_path, EXPORT, OLD + "\n" + pin)
    result = _check(tmp_path, base, head)
    assert (result.returncode == 0) == (alteration == "none"), result.stderr


def test_a_new_minimum_can_already_be_satisfied_by_the_lock(tmp_path: Path, base: str) -> None:
    _write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["webcolors>=25.10.0,<27"]')
    head = _commit(tmp_path, "raise minimum")
    result = _check(tmp_path, base, head)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("regenerated", ["old", "invalid", "missing"])
def test_a_lock_only_change_requires_the_new_version(
    tmp_path: Path, base: str, regenerated: str
) -> None:
    _lock(tmp_path, NEW)
    head = _commit(tmp_path, "update uv.lock")
    result = _check(tmp_path, base, head)
    assert result.returncode == 0, result.stderr
    if regenerated == "missing":
        (tmp_path / "uv.lock").unlink()
    elif regenerated == "invalid":
        _write(tmp_path, "uv.lock", "[[package")
    else:
        _lock(tmp_path, OLD)
    rejected = _check(tmp_path, base, head)
    assert rejected.returncode != 0 and "Traceback" not in rejected.stderr


def test_hash_edits_alone_do_not_establish_a_version_update(tmp_path: Path, base: str) -> None:
    _write(tmp_path, EXPORT, OLD + " \\\n    --hash=sha256:" + "a" * 64)
    head = _commit(tmp_path, "change only a hash")
    assert _check(tmp_path, base, head).returncode != 0


def test_classify_other_mixed_and_stale_heads(tmp_path: Path, base: str) -> None:
    _write(tmp_path, "Dockerfile.runtime", "FROM python:3.12")
    other = _commit(tmp_path, "container update")
    result = _check(tmp_path, base, other, "--classify")
    assert result.returncode == 0 and result.stdout.strip() == "other"
    _write(tmp_path, EXPORT, NEW)
    mixed = _commit(tmp_path, "also update a Python dependency")
    for old, head in ((base, mixed), (base, other), (mixed, mixed), ("0" * 40, mixed)):
        assert _check(tmp_path, old, head, "--classify").returncode != 0


def test_an_additional_request_cannot_disappear_behind_a_successful_first_one(
    tmp_path: Path, base: str
) -> None:
    _write(tmp_path, EXPORT, NEW)
    _commit(tmp_path, "first upgrade")
    _write(tmp_path, EXPORT, NEW + "\nanother==2")
    head = _commit(tmp_path, "second upgrade")
    _lock(tmp_path, NEW, "another==2")
    assert _check(tmp_path, base, head).returncode == 0
    _write(tmp_path, EXPORT, NEW)
    assert "another==2" in _check(tmp_path, base, head).stderr


@pytest.mark.parametrize("separator", ["==", " == ", "== ", " ==", "\t==\t"])
def test_pinned_constraint_cannot_be_missing_from_lock(
    tmp_path: Path, base: str, separator: str
) -> None:
    _write(tmp_path, "constraints-ci.txt", NEW.replace("==", separator))
    head = _commit(tmp_path, "pin the exact version")
    result = _check(tmp_path, base, head)
    assert result.returncode == 1 and NEW in result.stderr
    _lock(tmp_path, NEW)
    assert _check(tmp_path, base, head).returncode == 0


def test_unrecognized_exact_pin_requires_review(tmp_path: Path, base: str) -> None:
    _write(tmp_path, "constraints-ci.txt", "webcolors (==26.12.0)")
    head = _commit(tmp_path, "parenthesized version")
    result = _check(tmp_path, base, head)
    assert result.returncode == 1 and "constraints-ci.txt" in result.stderr


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX runner")
@pytest.mark.parametrize("mode", ["reverted", "refreshed", "unchanged"])
def test_only_a_valid_unchanged_head_can_enable_auto_merge(
    tmp_path: Path, base: str, mode: str
) -> None:
    import yaml

    # Exercise the actual workflow step with the resolver, pip and export stubbed.
    workflow = SCRIPT.parents[1] / ".github/workflows/dependency-auto-merge.yml"
    steps = yaml.safe_load(workflow.read_text())["jobs"]["refresh-lock"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Refresh uv.lock")
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    _write(tmp_path, "scripts/refresh_uv_lock.sh", ":")
    parent = _commit(tmp_path, "trusted base")
    _write(tmp_path, EXPORT, NEW)
    if mode == "unchanged":
        _lock(tmp_path, NEW)
    head = _commit(tmp_path, "requested version")
    tools = tmp_path / "tools"
    tools.mkdir()
    python = tools / "python"
    python.write_text("""#!/bin/sh
case "$1" in
    -I) exec "$INTERPRETER" "$@" ;;
    -m) test "$2" = pip ;;
    scripts/sync_pre_commit_revs.py) exit 0 ;;
    scripts/export_locked_requirements.py)
        if test "$MODE" = reverted; then git restore --source="$BASE_SHA" --worktree -- locks
        else sed -i 's/25.10.0/26.12.0/' uv.lock
        fi ;;
    *) exit 2 ;;
esac
""")
    python.chmod(0o755)
    output = tmp_path / "output"
    env = dict(
        os.environ,
        INTERPRETER=sys.executable,
        PATH=f"{tools}:{os.environ['PATH']}",
        MODE=mode,
        BASE_SHA=parent,
        HEAD_SHA=head,
        GITHUB_OUTPUT=str(output),
        TMPDIR=str(tmp_path),
    )
    run = subprocess.run(
        ["bash", "-ec", script], env=env, cwd=tmp_path, text=True, capture_output=True
    )
    received = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert received.pop("kind") == "python"
    if mode == "reverted":
        assert run.returncode and NEW in run.stderr
        assert received == {}
    else:
        assert run.returncode == 0, run.stderr
        assert received == (
            {"changed": "false", "checked_head": head}
            if mode == "unchanged"
            else {"changed": "true"}
        )


def test_quoted_pins_and_unrelated_changes_in_pyproject(tmp_path: Path, base: str) -> None:
    name = "pyproject.toml"
    content = (
        tmp_path / name
    ).read_text() + '\n[project.optional-dependencies]\ntest = ["webcolors==26.12.0",]\n'
    _write(tmp_path, name, content)
    head = _commit(tmp_path, "update optional capability")
    assert NEW in _check(tmp_path, base, head).stderr
    _lock(tmp_path, NEW)
    _write(tmp_path, name, content + '\n[tool.example]\nmode = "strict"\n')
    assert _check(tmp_path, base, head).returncode == 0
    _write(tmp_path, name, content.replace("test =", "other ="))
    assert _check(tmp_path, base, head).returncode != 0


def test_original_minimum_survives_unrelated_configuration(tmp_path: Path, base: str) -> None:
    name = "pyproject.toml"
    old = (tmp_path / name).read_text()
    latest = old.replace("25.0", "25.10")
    _write(tmp_path, name, latest)
    head = _commit(tmp_path, "raise minimum")
    _write(tmp_path, name, latest + '\n[tool.example]\nmode = "strict"\n')
    assert _check(tmp_path, base, head).returncode == 0
    _write(tmp_path, name, old)
    assert _check(tmp_path, base, head).returncode != 0


def test_required_ci_rechecks_a_synchronized_dependabot_head() -> None:
    import yaml

    ci = SCRIPT.parents[1] / ".github/workflows/ci.yml"
    job = yaml.safe_load(ci.read_text())["jobs"]["verify-change-action"]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    step = next(s for s in job["steps"] if s.get("name") == "Verify retained Dependabot targets")
    assert "dependabot[bot]" in step["if"] and "pull_request" in step["if"]
    assert not step.get("continue-on-error")
    assert "scripts/check_dependency_refresh.py" in step["run"]
    assert "--classify" in step["run"]
    assert "github.event.pull_request.head.sha" in step["env"]["HEAD_SHA"]


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX runner")
@pytest.mark.parametrize("preserved", [True, False])
def test_required_ci_uses_the_requested_git_objects_and_leaves_checkout_unchanged(
    tmp_path: Path, base: str, preserved: bool
) -> None:
    import yaml

    ci = SCRIPT.parents[1] / ".github/workflows/ci.yml"
    steps = yaml.safe_load(ci.read_text())["jobs"]["verify-change-action"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Verify retained Dependabot targets")
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    parent = _commit(tmp_path, "trusted base")
    _write(tmp_path, EXPORT, NEW)
    _commit(tmp_path, "requested upgrade")
    _lock(tmp_path, NEW)
    if not preserved:
        _write(tmp_path, EXPORT, OLD)
    head = _commit(tmp_path, REFRESH)
    _git(tmp_path, "checkout", "-q", "--detach", parent)
    before = _git(tmp_path, "worktree", "list", "--porcelain")
    run = subprocess.run(
        ["bash", "-ec", script],
        env=dict(os.environ, BASE_SHA=parent, HEAD_SHA=head, TMPDIR=str(tmp_path.parent)),
        cwd=tmp_path,
        text=True,
        capture_output=True,
    )
    assert (run.returncode == 0) == preserved, run.stderr
    assert _git(tmp_path, "worktree", "list", "--porcelain") == before
    assert _git(tmp_path, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    "mode", ["metadata", "standalone", "unrelated", "vanished", "also-updated", "conflict"]
)
def test_only_a_requested_change_can_refresh_root_metadata(
    tmp_path: Path, base: str, mode: str
) -> None:
    def snapshot(minimum: str, version: str = "25.10.0") -> str:
        return (
            '[[package]]\nname="webcolors"\nversion="' + version + '"\n'
            '[[package]]\nname="example"\nversion="1"\nsource = { editable = "." }\n'
            '[package.metadata]\nrequires-dist = [{name = "webcolors", specifier = ">='
            + minimum
            + ',<27"}]'
        )

    _write(tmp_path, "uv.lock", snapshot("25.0"))
    parent = _commit(tmp_path, "consistent baseline")
    if mode != "standalone":
        _write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["webcolors>=25.10.0,<27"]')
        _commit(tmp_path, "raise minimum")
    result = snapshot("25.10.0")
    if mode == "unrelated":
        result = result.replace('name="webcolors"', 'name="webcolors"\nmetadata={ignored=true}')
    _write(tmp_path, "uv.lock", result)
    head = _commit(tmp_path, REFRESH)
    if mode in {"also-updated", "conflict"}:
        # A merge from main can change another optional dependency in the root metadata.
        extra = (
            'name="other", specifier=">=2"'
            if mode == "also-updated"
            else 'name="webcolors", specifier=">=25.0,<27"'
        )
        _write(tmp_path, "uv.lock", result.replace("}]", "}, {" + extra + "}]"))
    if mode == "vanished":
        _write(tmp_path, "uv.lock", snapshot("25.0"))
    check = _check(tmp_path, parent, head)
    assert (check.returncode == 0) == (mode in {"metadata", "also-updated"}), check.stderr


def test_minimum_and_version_change_can_arrive_separately(tmp_path: Path, base: str) -> None:
    _write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["webcolors>=26,<27"]')
    _commit(tmp_path, "raise minimum")
    _lock(tmp_path, NEW)
    head = _commit(tmp_path, REFRESH)
    check = _check(tmp_path, base, head)
    assert check.returncode == 0, check.stderr
    _lock(tmp_path, OLD)
    assert _check(tmp_path, base, head).returncode != 0
