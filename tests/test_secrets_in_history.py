"""`security scan --history`: a credential deleted from the files is still in every clone.

The scan reads the git history for fixed-shape credentials that a commit added and the working
tree no longer holds, and reports each once, at the commit that added it, without printing it.
The `code_security` lane runs the scan with `--history` (PRODUCT_PLAN.md 3.8).

A history the scan could not read is never "no secrets in history": a shallow clone (the depth
of 1 that actions/checkout fetches by default), a repository git refuses to read, a partial
clone that cannot fetch what it lacks, or no git at all. The report says what it read, and the
lane lists what it did not; the release profile reads it as not tested (plan 3.9, rule 2).
"""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

import sdetkit.cli as cli
from sdetkit import lanes as lane
from sdetkit.front_door import code_security

_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
# Built from pieces so this file holds no credential of its own.
KEY = "AKIA" + "Q7ZL4M2XW9" + "PN3RKT"
SETTINGS = f'REGION = "eu-west-1"\nACCESS_KEY = "{KEY}"\n'


def _git(root: Path, *args: str) -> str:
    done = subprocess.run([*_GIT, *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _repo(tmp_path: Path, *, delete: bool = True) -> tuple[Path, str]:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    (root / "src" / "settings.py").write_text(SETTINGS, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "settings")
    added = _git(root, "rev-parse", "HEAD")
    if delete:
        (root / "src" / "settings.py").write_text('REGION = "eu-west-1"\n', encoding="utf-8")
        _git(root, "commit", "-qam", "drop the key")
    return root, added


def _scan(root: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> list[dict[str, Any]]:
    cli.main(["security", "scan", "--root", str(root), "--format", "json", "--fail-on", "none",
              *extra])  # fmt: skip
    out = capsys.readouterr().out
    assert KEY not in out, "the scan must never print the credential"
    return [f for f in json.loads(out)["findings"] if "SECRET" in f["rule_id"]]


def test_a_deleted_key_is_found_at_the_commit_that_added_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, added = _repo(tmp_path)

    findings = _scan(root, capsys, "--history")

    assert [(f["rule_id"], f["path"], f["line"], f["severity"]) for f in findings] == [
        ("SEC_SECRET_IN_HISTORY", "src/settings.py", 2, "error")
    ]
    assert added[:12] in findings[0]["message"]
    assert "Rotate this credential" in findings[0]["suggestion"]


def test_without_history_the_deleted_key_is_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)

    assert _scan(root, capsys) == []


def test_a_key_still_in_the_file_is_reported_once_by_the_file_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path, delete=False)

    findings = _scan(root, capsys, "--history")

    assert [(f["rule_id"], f["path"], f["line"]) for f in findings] == [
        ("SEC_SECRET_PATTERN", "src/settings.py", 2)
    ]


def test_a_rotated_key_can_be_allowlisted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    allowlist = tmp_path / "allow.json"
    allowlist.write_text(
        json.dumps({"entries": [{"rule_id": "SEC_SECRET_IN_HISTORY", "path": "src/settings.py"}]}),
        encoding="utf-8",
    )

    assert _scan(root, capsys, "--history", "--allowlist", str(allowlist)) == []


def test_outside_a_repository_there_is_no_history_to_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")

    assert _scan(root, capsys, "--history") == []


def test_the_code_security_lane_fails_on_a_key_in_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path)
    monkeypatch.setattr(lane, "LANES", {code_security.LANE_ID: code_security.LANE})

    record = lane.run_lanes(root).records[0]

    assert record["status"] == "failed"
    rules = [f["rule_id"] for f in record["findings"]]
    assert "security.SEC_SECRET_IN_HISTORY" in rules
    blocker = next(
        f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_IN_HISTORY"
    )
    assert blocker["severity"] == "blocker"
    assert "--history" in blocker["verify"]


# --- a history the scan could not read says so ---------------------------------------------------


def _clone(source: Path, dest: Path, *args: str) -> Path:
    subprocess.run(["git", "clone", "-q", *args, source.as_uri(), str(dest)], check=True,
                   capture_output=True)  # fmt: skip
    return dest


def _report(root: Path, capsys: pytest.CaptureFixture[str], fmt: str = "json") -> Any:
    cli.main(["security", "scan", "--root", str(root), "--history", "--format", fmt,
              "--fail-on", "none"])  # fmt: skip
    out = capsys.readouterr().out
    assert KEY not in out, "the scan must never print the credential"
    return json.loads(out) if fmt in ("json", "sarif") else out


def _in_history(payload: dict[str, Any]) -> list[str]:
    return [f["path"] for f in payload["findings"] if f["rule_id"] == "SEC_SECRET_IN_HISTORY"]


def test_a_full_clone_says_it_read_every_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    clone = _clone(root, tmp_path / "clone")

    for checkout in (root, clone):
        payload = _report(checkout, capsys)

        assert payload["history"] == {
            "status": "read",
            "commits": 3,
            "reason": None,
            "evidence": None,
            "command": None,
            "setup_command": None,
        }
        assert _in_history(payload) == ["src/settings.py"]
    assert "history: read 3 commits" in _report(clone, capsys, "text")


def test_a_shallow_clone_says_the_history_was_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1")

    payload = _report(shallow, capsys)

    # The key was deleted before the one commit this clone holds: it cannot be found here, and
    # the report must not read as if the history had nothing in it.
    assert _in_history(payload) == []
    history = payload["history"]
    assert history["status"] == "not_read"
    assert history["reason"] == "history not read: shallow clone"
    assert history["setup_command"] == "git fetch --unshallow"
    assert history["command"] == "git rev-parse --is-shallow-repository"
    assert history["commits"] == 1
    assert "printed true" in history["evidence"]
    text = _report(shallow, capsys, "text")
    assert "history not read: shallow clone" in text
    assert "git fetch --unshallow" in text


def test_the_setup_command_reads_the_key_a_shallow_clone_missed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1")
    _git(shallow, "fetch", "-q", "--unshallow")

    payload = _report(shallow, capsys)

    assert payload["history"]["status"] == "read"
    assert _in_history(payload) == ["src/settings.py"]


def test_a_shallow_clone_still_reports_a_key_in_the_commits_it_holds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    # Two commits deep: the commit that added the key and the one that deleted it.
    shallow = _clone(root, tmp_path / "shallow", "--depth", "2")

    payload = _report(shallow, capsys)

    assert _in_history(payload) == ["src/settings.py"]
    assert payload["history"]["status"] == "not_read"
    assert payload["history"]["commits"] == 2


def _history_probe_error(root: Path) -> str:
    """Check the real Git failure independently of the scanner."""
    result = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"], cwd=root, capture_output=True, text=True
    )
    assert result.returncode == 128, result
    assert "fatal:" in result.stderr, result.stderr
    return next(line for line in result.stderr.splitlines() if line.startswith("fatal:"))


def test_a_broken_git_folder_reads_history_not_read_with_git_s_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LC_ALL", "C")
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    # A worktree whose repository is gone: git cannot read anything here.
    (root / ".git").write_text(f"gitdir: {tmp_path / 'gone'}\n", encoding="utf-8")
    # Git versions differ in how they describe a dangling gitfile.
    error = _history_probe_error(root)

    history = _report(root, capsys)["history"]

    assert history["status"] == "not_read"
    assert history["reason"] == f"history not read: {error}"
    assert history["command"] == "git rev-parse --is-shallow-repository"
    assert history["evidence"].startswith(f"{history['command']} exited 128: {error}")
    assert history["setup_command"] == "Fix what git reports, then run the scan again."


def _refused_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # A runner's safe.directory rules can trust the checkout despite the simulated owner.
    # Isolate all sources of those rules and keep the repair command inside this fixture.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.setenv("LC_ALL", "C")
    root, _ = _repo(tmp_path)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    assert _history_probe_error(root).startswith("fatal: detected dubious ownership")
    return root


def test_a_repository_git_refuses_names_the_command_git_gives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _refused_repo(tmp_path, monkeypatch)

    payload = _report(root, capsys)

    history = payload["history"]
    assert history["status"] == "not_read"
    assert history["reason"].startswith("history not read: fatal: detected dubious ownership")
    assert history["setup_command"].startswith("git config --global --add safe.directory ")
    assert _in_history(payload) == []


def test_the_command_for_a_refused_folder_with_a_space_in_its_path_makes_it_readable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _refused_repo(tmp_path / "a folder", monkeypatch)

    setup = _report(root, capsys)["history"]["setup_command"]
    # Run as a shell reads it. git quotes such a folder itself: quoted twice, the command names a
    # folder that does not exist, and git goes on refusing the repository. It runs outside any
    # repository: with this test's switch on, git 2.34 refuses `git config` in one.
    command = shlex.split(setup)
    assert command == [
        "git",
        "config",
        "--global",
        "--add",
        "safe.directory",
        root.resolve().as_posix(),
    ]
    subprocess.run(command, cwd=tmp_path, check=True, capture_output=True)
    payload = _report(root, capsys)

    assert payload["history"]["status"] == "read"
    assert _in_history(payload) == ["src/settings.py"]


@pytest.mark.parametrize(
    "settings",
    [
        "[diff]\n\tnoprefix = true\n",
        "[diff]\n\tsrcPrefix = old/\n\tdstPrefix = new/\n",
        "[log]\n\tshowRoot = false\n",
    ],
    ids=["no-prefix", "own-prefixes", "no-first-commit-diff"],
)
def test_the_person_s_git_settings_do_not_hide_a_key_in_history(
    settings: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    # In the first commit: git leaves a first commit's diff out when log.showRoot is false.
    (root / "src" / "settings.py").write_text(SETTINGS, encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    (root / "src" / "settings.py").write_text('REGION = "eu-west-1"\n', encoding="utf-8")
    _git(root, "commit", "-qam", "drop the key")
    config = tmp_path / "gitconfig"
    config.write_text(settings, encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    payload = _report(root, capsys)

    # A history read with every added line skipped would say "read" and find nothing.
    assert payload["history"]["status"] == "read"
    assert _in_history(payload) == ["src/settings.py"]


def _monorepo(tmp_path: Path) -> Path:
    """A repository whose `services/api` folder is the project: a key was added and deleted
    there, and another in the folder next to it."""

    repo = tmp_path / "mono"
    folders = ("services/api", "services/web")
    for folder in folders:
        (repo / folder).mkdir(parents=True)
        (repo / folder / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    for folder in folders:
        (repo / folder / "settings.py").write_text(SETTINGS, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "settings")
    for folder in folders:
        (repo / folder / "settings.py").write_text('REGION = "eu-west-1"\n', encoding="utf-8")
    _git(repo, "commit", "-qam", "drop the keys")
    return repo


def test_a_folder_inside_a_repository_has_the_history_of_its_files_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _monorepo(tmp_path) / "services" / "api"

    payload = _report(project, capsys)

    # The folder has no .git of its own: its history is the repository's, read for its files,
    # with paths from the folder. The key next to it is not this project's.
    assert (payload["history"]["status"], payload["history"]["commits"]) == ("read", 3)
    found = [f for f in payload["findings"] if f["rule_id"] == "SEC_SECRET_IN_HISTORY"]
    assert [(f["path"], f["line"]) for f in found] == [("settings.py", 2)]


def test_a_folder_inside_a_shallow_clone_says_the_history_was_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shallow = _clone(_monorepo(tmp_path), tmp_path / "shallow", "--depth", "1")

    history = _report(shallow / "services" / "api", capsys)["history"]

    assert history["status"] == "not_read"
    assert history["reason"] == "history not read: shallow clone"
    assert history["setup_command"] == "git fetch --unshallow"


def test_a_partial_clone_that_cannot_fetch_the_history_reads_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    _git(root, "config", "uploadpack.allowFilter", "true")
    partial = _clone(root, tmp_path / "partial", "--filter=blob:none")
    # Offline: the blobs of older commits are fetched when read, and the remote is gone.
    root.rename(tmp_path / "gone")

    payload = _report(partial, capsys)

    # git says the clone is not shallow; it is `git log` that fails.
    history = payload["history"]
    assert history["status"] == "not_read"
    assert history["reason"].startswith("history not read: fatal: ")
    assert history["command"].startswith("git -c core.quotepath=off log --all ")
    assert " exited 128: " in history["evidence"]
    assert _in_history(payload) == []


def test_without_git_a_repository_s_history_is_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _repo(tmp_path)
    nothing = tmp_path / "no-tools"
    nothing.mkdir()
    monkeypatch.setenv("PATH", str(nothing))

    history = _report(root, capsys)["history"]

    assert history["status"] == "not_read"
    assert history["reason"] == "history not read: git was not found on PATH"
    assert (
        history["setup_command"] == "Install git, or put it on PATH: https://git-scm.com/downloads"
    )


def test_outside_a_repository_the_report_says_there_is_no_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")

    history = _report(root, capsys)["history"]

    assert history["status"] == "no_repository"
    assert history["reason"] == "not in a git repository: there is no history to read"
    assert history["setup_command"] is None


def test_a_repository_with_no_commit_yet_has_read_its_whole_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "new"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")

    history = _report(root, capsys)["history"]

    assert (history["status"], history["commits"]) == ("read", 0)


def test_without_history_the_report_has_no_history_field(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)

    cli.main(["security", "scan", "--root", str(root), "--format", "json", "--fail-on", "none"])

    assert "history" not in json.loads(capsys.readouterr().out)


def test_sarif_tells_the_code_scanning_page_the_history_was_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1")

    [invocation] = _report(shallow, capsys, "sarif")["runs"][0]["invocations"]

    assert invocation["executionSuccessful"] is True
    [note] = invocation["toolExecutionNotifications"]
    assert note["level"] == "warning"
    assert note["message"]["text"] == (
        "history not read: shallow clone. To read it: git fetch --unshallow"
    )
    assert "invocations" not in _report(root, capsys, "sarif")["runs"][0]


# --- the code_security lane ----------------------------------------------------------------------


def _lane(root: Path, monkeypatch: pytest.MonkeyPatch, profile: str = "default") -> dict[str, Any]:
    monkeypatch.setattr(lane, "LANES", {code_security.LANE_ID: code_security.LANE})
    [record] = lane.run_lanes(root, profile=profile).records
    assert lane.validate_lane(record, project_root=root) == []
    return record


def _history_notes(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in record["findings"] if f["rule_id"] == "security.history_not_read"]


def test_the_lane_lists_a_shallow_clone_and_passes_in_the_default_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1").resolve()

    record = _lane(shallow, monkeypatch)

    assert record["status"] == "passed"
    [note] = _history_notes(record)
    assert note["severity"] == "minor"
    assert note["message"] == "history not read: shallow clone"
    assert note["fix"] == "git fetch --unshallow"
    assert note["location"] == {"command": "git rev-parse --is-shallow-repository"}
    assert "printed true" in note["evidence"]
    assert "--history" in note["verify"]


def test_the_release_profile_reads_an_unread_history_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1").resolve()

    record = _lane(shallow, monkeypatch, profile="release")

    assert record["status"] == "not_run"
    assert record["not_run_reason"].startswith("history not read: shallow clone")
    assert record["setup_command"] == "git fetch --unshallow"
    assert record["tool_runs"], "the scan ran: its run is the evidence"
    assert len(_history_notes(record)) == 1


def test_the_release_profile_keeps_a_found_credential_a_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path, delete=False)
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1").resolve()

    record = _lane(shallow, monkeypatch, profile="release")

    # NO_SHIP outranks NOT_RUN: an unread history never softens a credential in the files.
    assert record["status"] == "failed"
    rules = [f["rule_id"] for f in record["findings"]]
    assert "security.SEC_SECRET_PATTERN" in rules
    assert "security.history_not_read" in rules


def test_the_release_profile_reads_a_lane_in_review_with_an_unread_history_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path)
    digest = "import hashlib\n\n\ndef f(b):\n    return hashlib.md5(b)\n"
    (root / "src" / "digest.py").write_text(digest, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "digest")
    shallow = _clone(root, tmp_path / "shallow", "--depth", "1").resolve()

    default = _lane(shallow, monkeypatch)
    release = _lane(shallow, monkeypatch, profile="release")

    assert default["status"] == "review"
    # REVIEW exits 1, which a pipeline may let through: a release with the history unread
    # reads not tested, and the major finding stays listed.
    assert release["status"] == "not_run"
    rules = [f["rule_id"] for f in release["findings"]]
    assert "security.SEC_WEAK_HASH" in rules
    assert "security.history_not_read" in rules


def test_the_lane_fails_a_folder_whose_history_in_the_repository_holds_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    project = (_monorepo(tmp_path) / "services" / "api").resolve()

    for profile in ("default", "release"):
        record = _lane(project, monkeypatch, profile=profile)

        assert record["status"] == "failed", profile
        found = [f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_IN_HISTORY"]
        assert [f["location"] for f in found] == [{"file": "settings.py", "line": 2}]
        assert _history_notes(record) == []


def test_the_release_profile_reads_a_git_failure_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = _refused_repo(tmp_path, monkeypatch)

    default = _lane(root.resolve(), monkeypatch)
    release = _lane(root.resolve(), monkeypatch, profile="release")

    assert default["status"] == "passed"
    [note] = _history_notes(default)
    assert note["message"].startswith("history not read: fatal: detected dubious ownership")
    assert note["fix"].startswith("git config --global --add safe.directory ")
    assert release["status"] == "not_run"
    assert "dubious ownership" in release["not_run_reason"]
    assert release["setup_command"].startswith("git config --global --add safe.directory ")


def test_a_full_clone_has_no_history_note_in_either_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "clean"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    clone = _clone(root, tmp_path / "clone").resolve()

    for profile in ("default", "release"):
        record = _lane(clone, monkeypatch, profile=profile)

        assert record["status"] == "passed", profile
        assert _history_notes(record) == []


def test_a_report_that_does_not_say_what_it_read_counts_as_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")

    def silent_scan(ctx: lane.LaneContext, args: Any, *, name: str) -> tuple[Any, Any, Any]:
        tool_run = lane.run_tool(["git", "--version"], cwd=ctx.root,
                                 evidence_dir=ctx.evidence_dir, name=name)  # fmt: skip
        return tool_run, list(args), {"version": 1, "findings": []}

    monkeypatch.setattr(code_security.common, "run_report", silent_scan)

    default = _lane(root.resolve(), monkeypatch)
    release = _lane(root.resolve(), monkeypatch, profile="release")

    [note] = _history_notes(default)
    assert note["message"] == "history not read: the scan's report does not say what it read"
    assert default["status"] == "passed"
    assert release["status"] == "not_run"
