"""A member omitted by the default package selection can be the only one failing."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, doctor_tools, repo_model
from sdetkit.gates import gate


def _workspace(root: Path, *commands: str) -> None:
    # This is an explicit workspace member even though it lives under tests/.
    for directory, name in [(".", "app"), ("tests/client", "client")]:
        crate = root / directory
        (crate / "src").mkdir(parents=True)
        manifest = f'[package]\nname = "{name}"\nversion = "1.0.0"\nedition = "2021"\n'
        if directory == ".":
            manifest += '[workspace]\nmembers = ["tests/client"]\n'
        (crate / "Cargo.toml").write_text(manifest, encoding="utf-8")
        (crate / "src/lib.rs").write_text("#[test] fn ordinary() {}\n", encoding="utf-8")
    workflow = root / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "name: Rust\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        + "".join(f"      - run: {cmd}\n" for cmd in commands),
        encoding="utf-8",
    )


def _reports(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    expected: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    monkeypatch.chdir(root)
    monkeypatch.delenv("SDETKIT_DOCTOR_NO_TOOLS", raising=False)
    status = 0 if expected == "SHIP" else 2
    fast_rc = gate.main(["fast", "--only", "tests", "--format", "json"])
    fast = json.loads(capsys.readouterr().out)
    doctor_rc = doctor.main(["--no-workspace", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert (fast_rc, fast["verdict"]["decision"]) == (status, expected)
    assert (doctor_rc, report["verdict"]["decision"]) == (status, expected)
    return fast, report


@pytest.mark.parametrize("option", ["--all", "--workspace"])
def test_ci_workspace_selection_keeps_each_requested_run(tmp_path: Path, option: str) -> None:
    _workspace(tmp_path, "cargo test", f"cargo test {option}", "cargo test --workspace")
    [suite] = repo_model.build_repo_model(tmp_path).test_suites
    assert suite.commands == ("cargo test", "cargo test --workspace")
    assert suite.rust_test_selection == option
    assert "workspace" in gate._suite_reuse_problem({}, tmp_path)


@pytest.mark.skipif(not shutil.which("cargo"), reason="needs cargo")
def test_a_member_failure_and_repair_reach_gate_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workspace(tmp_path, "cargo test --workspace")
    member = tmp_path / "tests/client/src/lib.rs"
    member.write_text("#[test] fn member_only() { assert_eq!(1, 2); }\n", encoding="utf-8")
    fast, report = _reports(monkeypatch, capsys, tmp_path, "NO_SHIP")
    [step] = fast["steps"]
    assert step["cmd"] == ["cargo", "test", "--workspace"]
    assert "member_only" in step["stdout"]
    assert "--workspace" in json.dumps(report["findings"])
    member.write_text("#[test] fn member_only() { assert_eq!(2, 2); }\n", encoding="utf-8")
    repaired, _ = _reports(monkeypatch, capsys, tmp_path, "SHIP")
    assert "member_only" in repaired["steps"][0]["stdout"]


@pytest.mark.parametrize(
    "extra",
    [
        "cargo test --workspace --exclude client",
        "cargo test --workspace --features ${{ matrix.features }}",
        "cargo test --all -- --ignored",
        "cargo test --target wasm32-unknown-unknown --workspace",
        "cargo nextest run --workspace",
    ],
)
def test_never_substitute_the_default_selection_for_an_unresolved_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], extra: str
) -> None:
    _workspace(tmp_path, "cargo test", extra)
    [suite] = repo_model.build_repo_model(tmp_path).test_suites
    assert suite.commands == ("cargo test",)
    _fake(monkeypatch, 0, _PASSED)
    fast, _ = _reports(monkeypatch, capsys, tmp_path, "NOT_RUN")
    assert "workspace" in json.dumps(fast["verdict"]["reasons"])
    assert "workspace" in gate._suite_reuse_problem({}, tmp_path)
    _fake(monkeypatch, 101, "test result: FAILED. 0 passed; 1 failed")
    _reports(monkeypatch, capsys, tmp_path, "NO_SHIP")


_PASSED = "running 1 test\ntest member_only ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s\n"


def _fake(monkeypatch: pytest.MonkeyPatch, rc: int, stdout: str) -> None:
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: name)

    def run(command: list[str], cwd: Path) -> dict[str, Any]:
        return {
            "cmd": command,
            "ok": rc == 0,
            "rc": rc,
            "stdout": stdout,
            "stderr": "     Running unittests src/lib.rs (target/debug/deps/app)\n",
            "duration_ms": 1,
        }

    def tool(command: list[str], cwd: Path, timeout: int | None) -> doctor_tools._Result:
        return doctor_tools._Result(rc, stdout, run(command, cwd)["stderr"], 1)

    monkeypatch.setattr(gate, "_run", run)
    monkeypatch.setattr(doctor_tools, "_run", tool)


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (_PASSED, "SHIP"),
        ("running 1 test\ntest member_only ... FAILED\n", "NO_SHIP"),
        ("", "NOT_RUN"),
        (
            "running 0 tests\ntest result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s\n",
            "NOT_RUN",
        ),
        (_PASSED.replace("1 passed", "2 passed"), "NOT_RUN"),
        (_PASSED.replace(" ... ok", " ... ignored"), "NOT_RUN"),
        (_PASSED.replace("0 filtered", "1 filtered"), "NOT_RUN"),
        (
            _PASSED.replace("1 passed; 0 failed", "0 passed; 1 failed").replace("ok", "FAILED"),
            "NO_SHIP",
        ),
    ],
)
def test_cargo_success_requires_evidence_of_executed_tests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdout: str,
    expected: str,
) -> None:
    _workspace(tmp_path, "cargo test --workspace")
    _fake(monkeypatch, 0, stdout)
    _reports(monkeypatch, capsys, tmp_path, expected)


def test_a_restricted_selection_alone_does_not_run_unrelated_default_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workspace(tmp_path, "cargo test --workspace --exclude app")
    _fake(monkeypatch, 101, "excluded app would fail")
    fast, report = _reports(monkeypatch, capsys, tmp_path, "NOT_RUN")
    assert not fast["steps"]
    assert "workspace" in json.dumps(report["tool_runs"])
    assert "excluded app would fail" not in json.dumps(report)


@pytest.mark.skipif(not shutil.which("cargo"), reason="needs cargo")
def test_a_failed_default_run_is_replayed_with_its_own_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workspace(tmp_path, "cargo test", "cargo test --workspace")
    (tmp_path / "src/lib.rs").write_text(
        "#[test] fn root_only() { assert_eq!(1, 2); }\n", encoding="utf-8"
    )
    fast, report = _reports(monkeypatch, capsys, tmp_path, "NO_SHIP")
    assert fast["steps"][0]["cmd"] == ["cargo", "test"]
    assert "root_only" in json.dumps(report["findings"])
    assert "--workspace" not in json.dumps(report["findings"])


def test_release_rejects_a_cached_pass_that_only_ran_the_default_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workspace(tmp_path, "cargo test --workspace")
    monkeypatch.setattr(
        gate, "git_provenance", lambda root: {"head_sha": "d" * 40, "tree_clean": True}
    )
    _fake(monkeypatch, 0, _PASSED)
    fast, _ = _reports(monkeypatch, capsys, tmp_path, "SHIP")
    [step] = fast["steps"]
    step["cmd"] = ["cargo", "test"]
    step["chain"] = [{"cmd": step["cmd"], "rc": 0}]
    previous = tmp_path / "fast.json"
    previous.write_text(json.dumps(fast), encoding="utf-8")
    reused, reason = gate._reused_fast_step(previous, tmp_path)
    assert reused is None and "workspace" in reason
