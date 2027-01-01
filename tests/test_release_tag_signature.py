"""Run the real release entry checks, with disposable Git objects and SSH signers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release.yml"
SCRIPT = ROOT / "scripts/verify_release_tag.py"
TAG = "v1.2.3"


def _steps() -> dict[str, dict]:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    return {s["name"]: s for s in steps if "name" in s}


def test_trust_material_is_independent_of_the_tag() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    checkout = jobs["build"]["steps"][0]
    assert checkout["with"]["ref"] == "refs/heads/main"
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    step = _steps()["Checkout requested tag"]
    assert "if" not in step and not step.get("continue-on-error")
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert step["env"]["RELEASE_TAG"] == "${{ steps.tag.outputs.value }}"
    run = step["run"]
    assert "users/$GITHUB_REPOSITORY_OWNER/ssh_signing_keys" in run
    assert "--paginate --jq '@json'" in run
    assert (
        run.index("gh api")
        < run.index("scripts/verify_release_tag.py")
        < run.index("git checkout --detach")
    )
    for job in ("qualify-wheel", "verify-pypi"):
        assert 'test "$(git rev-parse HEAD)" = "$SOURCE_SHA"' in str(jobs[job]["steps"])


@pytest.mark.parametrize(
    ("event", "ref", "requested", "ok"),
    [
        ("push", f"refs/tags/{TAG}", "", True),
        ("workflow_dispatch", f"refs/tags/{TAG}", TAG, True),
        ("workflow_dispatch", "refs/heads/main", TAG, False),
        ("workflow_dispatch", f"refs/tags/{TAG}", "v1.2.4", False),
        ("workflow_dispatch", f"refs/tags/{TAG}", "", False),
        ("push", "refs/tags/v1.2.3-rc", "", False),
    ],
)
def test_entry_requires_the_exact_event_tag(
    tmp_path: Path, event: str, ref: str, requested: str, ok: bool
) -> None:
    output = tmp_path / "out"
    result = subprocess.run(
        ["bash", "-e", "-c", _steps()["Resolve and validate tag"]["run"]],
        env={
            **os.environ,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF": ref,
            "GITHUB_REF_TYPE": "tag" if ref.startswith("refs/tags/") else "branch",
            "GITHUB_REF_NAME": ref.split("/", 2)[2],
            "GITHUB_OUTPUT": str(output),
            "REQUESTED_TAG": requested,
        },
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) is ok
    if ok:
        assert output.read_text(encoding="utf-8").strip() == f"value={TAG}"
    else:
        assert not output.exists()


def _run(root: Path, *args: str) -> str:
    return subprocess.run(args, cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _key(root: Path, name: str) -> str:
    _run(root, "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", name)
    return (root / (name + ".pub")).read_text(encoding="utf-8").strip()


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str, str]:
    if not shutil.which("ssh-keygen"):
        pytest.skip("Git SSH signing needs OpenSSH")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)
    key = _key(tmp_path, "owner")
    _run(tmp_path, "git", "init", "-q")
    for option, value in (
        ("user.name", "Fixture"),
        ("user.email", "fixture@example.invalid"),
        ("gpg.format", "ssh"),
        ("user.signingkey", str(tmp_path / "owner")),
    ):
        _run(tmp_path, "git", "config", option, value)
    _run(tmp_path, "git", "commit", "-qm", "fixture", "--allow-empty")
    head = _run(tmp_path, "git", "rev-parse", "HEAD")
    _run(tmp_path, "git", "tag", "-s", TAG, "-m", "fixture")
    return tmp_path, head, key


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "tag-oid",
        "rotated",
        "stranger",
        "unregistered",
        "malformed",
        "injected",
        "missing",
        "lightweight",
        "unsigned",
        "retargeted",
        "renamed",
        "nested",
        "edited",
    ],
)
def test_release_tag_signature(project: tuple[Path, str, str], case: str) -> None:
    root, head, owner = project
    tag = TAG
    pages = [[{"key": owner}]]
    if case in ("stranger", "rotated"):
        pages = [[{"key": _key(root, "other")}]]
        if case == "rotated":
            pages.append([{"key": owner}])
    elif case == "unregistered":
        pages = [[]]
    elif case == "injected":
        pages = [[{"key": _key(root, "other") + "\n* " + owner}]]
    elif case == "malformed":
        pages = [[{}]]
    elif case in ("missing", "lightweight", "unsigned"):
        _run(root, "git", "tag", "-d", tag)
        if case == "lightweight":
            _run(root, "git", "tag", tag)
        if case == "unsigned":
            _run(root, "git", "tag", "-a", tag, "-m", "unsigned")
    elif case == "retargeted":
        head = "0" * 40
    elif case == "renamed":
        tag = "v2.0.0"
        _run(root, "git", "tag", tag, TAG)
    elif case == "nested":
        tag = "v2.0.0"
        _run(root, "git", "tag", "-s", tag, "-m", "outer", TAG)
    elif case == "edited":
        data = _run(root, "git", "cat-file", "tag", tag)
        (root / "payload").write_text(
            data.replace("fixture\n-----", "edited\n-----") + "\n", encoding="utf-8"
        )
        oid = _run(root, "git", "hash-object", "-t", "tag", "-w", "payload")
        _run(root, "git", "update-ref", "refs/tags/" + tag, oid)
    revision = _run(root, "git", "rev-parse", tag) if case == "tag-oid" else head
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), tag, revision],
        cwd=root,
        input="\n".join(json.dumps(page) for page in pages),
        text=True,
        capture_output=True,
        check=False,
    )
    if case in ("valid", "rotated", "tag-oid"):
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == head
    else:
        assert result.returncode != 0 and not result.stdout
        assert "Release blocked" in result.stderr


@pytest.mark.parametrize("lookup", ["owner", "empty", "interrupted"])
def test_workflow_checkout_waits_for_a_complete_lookup(
    project: tuple[Path, str, str], lookup: str
) -> None:
    root, target, owner = project
    scripts = root / "scripts"
    scripts.mkdir()
    shutil.copy(SCRIPT, scripts)
    _run(root, "git", "commit", "-qm", "newer main", "--allow-empty")
    before = _run(root, "git", "rev-parse", "HEAD")
    # Test the exact shell pipeline, including an API that printed a valid
    # page before failing. Never contact GitHub or invoke a publish job.
    stub = r"""
    gh() {
      [[ "$*" == "api --paginate --jq @json users/fixture/ssh_signing_keys" ]] || return 3
      printf '%s\n' "$PAGES"
      return "$STATUS"
    }
    """
    result = subprocess.run(
        ["bash", "-e", "-c", stub + _steps()["Checkout requested tag"]["run"]],
        cwd=root,
        env={
            **os.environ,
            "GITHUB_REPOSITORY_OWNER": "fixture",
            "GITHUB_SHA": target,
            "RELEASE_TAG": TAG,
            "PAGES": json.dumps([] if lookup == "empty" else [{"key": owner}]),
            "STATUS": "1" if lookup == "interrupted" else "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is (lookup == "owner"), result.stderr
    assert _run(root, "git", "rev-parse", "HEAD") == (target if lookup == "owner" else before)
