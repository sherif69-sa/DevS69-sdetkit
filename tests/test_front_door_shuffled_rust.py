"""Rust order evidence comes from the serial libtest harness in each Cargo target."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes
from sdetkit.front_door import flakiness, shuffled
from sdetkit.repo_model import RepoModel, build_repo_model
from sdetkit.repo_model import TestSuite as Suite

OPT_IN = "SDETKIT_RUST_SHUFFLE_TOOLCHAIN"
CLEAN = """#[test] fn first() {}
#[test] fn last() {}
"""
LEAK = """#![cfg(test)]
use std::sync::atomic::{AtomicBool, Ordering};
static SEEN: AtomicBool = AtomicBool::new(false);
#[test] fn first() { println!("Running cleanup"); println!("running 1 test"); assert!(!SEEN.load(Ordering::Relaxed)); }
#[test] fn last() { SEEN.store(true, Ordering::Relaxed); }
"""
DOCS = """//! ```
//! assert_eq!(1 + 1, 2);
//! ```
//!
//! ```
//! assert_eq!(2 + 2, 4);
//! ```
"""


def _project(path: Path, source: str) -> Path:
    root = path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "Cargo.toml").write_text(
        '[package]\nname = "tiny"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (root / "Cargo.lock").write_text(
        'version = 3\n\n[[package]]\nname = "tiny"\nversion = "0.1.0"\n'
    )
    (root / "src/lib.rs").write_text(source)
    (root / "tests/second.rs").write_text(CLEAN)
    return root


def _record(root: Path, *others: Suite) -> dict[str, Any]:
    suite = Suite("rust", ".", ("cargo test",), env=(("RUSTFLAGS", "-Dwarnings"),))
    model = RepoModel(root, ("rust",), (), (), ("cargo",), (), (), (), (suite, *others), 4, False)
    record = flakiness.run(model, lanes.LaneContext(root, root.parent / "evidence"))
    assert lanes.validate_lane(record, project_root=root) == []
    return record


def _nightly() -> bool:
    if not shutil.which("cargo") or not shutil.which("rustc"):
        return False
    prefix = ["rustup", "run", os.environ[OPT_IN]] if os.environ.get(OPT_IN) else []
    if prefix and (
        not re.fullmatch(r"nightly-\d{4}-\d\d-\d\d", prefix[-1]) or not shutil.which("rustup")
    ):
        return False
    return (
        "-nightly"
        in subprocess.run(
            [*prefix, "rustc", "--version"],
            env={**os.environ, "RUSTUP_AUTO_INSTALL": "0"},
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        ).stdout
    )


@pytest.mark.parametrize("source", [CLEAN, LEAK], ids=["clean", "order-dependent"])
def test_real_libtest_reports_every_seed_and_replays_the_whole_order(
    tmp_path: Path, source: str
) -> None:
    if not _nightly():
        pytest.skip("needs an active Rust nightly")
    root = _project(tmp_path, DOCS + source)
    before = (root / "Cargo.lock").read_bytes()
    record = _record(root)
    assert record["status"] == ("passed" if source == CLEAN else "review"), record
    assert not (root / "target").exists()
    assert (root / "Cargo.lock").read_bytes() == before
    for seed, run in zip((None, *shuffled.SEEDS), record["tool_runs"], strict=True):
        output = Path(run["stdout"]).read_text()
        assert "--test-threads=1" in run["command"]
        if seed is None:
            assert "shuffle seed:" not in output
        else:
            assert output.count(f"(shuffle seed: {seed})") == 3
        evidence = Path(run["stdout"]).with_suffix(".xml").read_text()
        assert "Doc-tests tiny" in evidence
    if source == LEAK:
        [finding] = record["findings"]
        assert finding["rule_id"] == "flakiness.flaky_test"
        assert "src/lib.rs::first" in finding["message"].replace("\\", "/")
        command = finding["location"]["command"]
        replay = shlex.split(command) if os.name != "nt" else command
        assert "--shuffle-seed" in command and "--no-fail-fast" in command
        rerun = subprocess.run(
            replay,
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
            env={**os.environ, "CARGO_TARGET_DIR": str(tmp_path / "replay")},
        )
        assert rerun.returncode != 0 and "test first ... FAILED" in rerun.stdout
        assert "tests/second.rs" in rerun.stderr.replace("\\", "/")


def test_seeded_headers_preserve_target_identity_and_ignore_doctests() -> None:
    from sdetkit.rust_tests import merge_streams, read_cargo_output

    stderr = " Running unittests src/lib.rs (x)\n Running tests/second.rs (y)\n Doc-tests tiny\n"
    stdout = (
        "running 1 test (shuffle seed: 2028)\ntest first ... ok\n"
        "running 1 test (shuffle seed: 2028)\ntest first ... FAILED\n"
        "running 1 test\ntest from_docs ... ok\n"
    )
    assert read_cargo_output(merge_streams(stderr, stdout)) == {
        "src/lib.rs::first": "passed",
        "tests/second.rs::first": "failed",
    }


@pytest.mark.parametrize(
    "value", ["nightly", "stable", "nightly-2026-02-31", "nightly-2026-12-15 --install"]
)
def test_unpinned_or_invalid_opt_in_is_refused_before_a_tool_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv(OPT_IN, value)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("invoked a tool"))
    record = _record(_project(tmp_path, CLEAN))
    assert record["status"] == "not_run" and OPT_IN in record["not_run_reason"]


def _fake_cargo(monkeypatch: pytest.MonkeyPatch, mode: str) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setenv(OPT_IN, "nightly-2026-12-15")
    monkeypatch.setenv("RUST_TEST_SHUFFLE_SEED", "1")
    monkeypatch.setenv("RUST_TEST_SHUFFLE", "1")
    monkeypatch.setenv("CARGO_ENCODED_RUSTFLAGS", "-Awarnings")
    monkeypatch.setattr(shutil, "which", lambda name, **kw: f"/bin/{name}")

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        args = [Path(argv[0]).name, *argv[1:]]
        assert args[:3] == ["rustup", "run", "nightly-2026-12-15"]
        assert kwargs["env"]["RUSTUP_AUTO_INSTALL"] == "0"
        if args[3:] == ["rustc", "--version"]:
            if mode == "missing":
                return subprocess.CompletedProcess(args, 1, "", "not installed")
            return subprocess.CompletedProcess(args, 0, "rustc 1.102.0-nightly (test)", "")
        assert args[3:5] == ["cargo", "test"]
        assert kwargs["env"]["RUSTFLAGS"] == "-Dwarnings"
        for key in ("RUST_TEST_SHUFFLE", "RUST_TEST_SHUFFLE_SEED", "CARGO_ENCODED_RUSTFLAGS"):
            assert key not in kwargs["env"]
        assert "--locked" in args and "--offline" in args
        calls.append(args)
        seed = args[args.index("--shuffle-seed") + 1] if "--shuffle-seed" in args else None
        if mode == "timeout" and seed or mode == "baseline timeout" and not seed:
            raise subprocess.TimeoutExpired(args, 600)
        if seed and (mode == "rejected" or (mode == "single nonzero" and seed == "31")):
            return subprocess.CompletedProcess(args, 1, "", "unsupported flag")
        targets = "Running unittests src/lib.rs (tiny)\nRunning tests/second.rs (second)\n"
        output = ""
        for target in ("unit", "integration"):
            shown = seed
            if target == "integration" and seed and mode in ("wrong seed", "no seed"):
                shown = "999" if mode == "wrong seed" else None
            label = f" (shuffle seed: {shown})" if shown else ""
            ids = ["last", "first"] if seed and mode != "same order" else ["first", "last"]
            if mode == "one unchanged" and target == "integration":
                ids = ["first", "last"]
            if mode in ("baseline ignored", "baseline missing") and target == "unit":
                if seed or mode == "baseline ignored":
                    ids.append("third")
            if mode == "missing test" and seed == str(shuffled.SEEDS[0]):
                ids.pop()
            count = len(ids)
            if mode == "unread" and seed:
                count += 1 if target == "unit" else -1
            output += f"running {count} tests{label}\n"
            for name in ids:
                skipped = seed and (
                    mode == "all skipped" or (mode == "one skipped" and seed == "31")
                )
                status = "ignored" if skipped else "ok"
                if mode == "baseline ignored" and not seed and name == "third":
                    status = "ignored"
                if mode == "always fails" and target == "unit" and name == "first":
                    status = "FAILED"
                output += f"test {name} ... {status}\n"
            output += "test result: ok.\n"
        if mode == "duplicate" and seed:
            output = output.replace("test last ... ok", "test last ... FAILED\ntest last ... ok", 1)
        if mode == "nested output":
            exit_code = 101 if seed else 0
            if seed:
                output = output.replace(
                    "test first ... ok\ntest result: ok.",
                    "test first ... FAILED\nfailures:\n---- first stdout ----\nrunning 1 test\n"
                    "test first ... ok\nfailures:\n    first\n\ntest result: FAILED.",
                    1,
                )
            return subprocess.CompletedProcess(args, exit_code, output, targets)
        if mode in ("lost ignored target", "lost empty target") and seed != "31":
            targets += "Running tests/more.rs (more)\n"
            if mode == "lost empty target":
                output += f"running 0 tests{label}\ntest result: ok.\n"
            else:
                output += f"running 1 test{label}\ntest slow ... ignored\ntest result: ok.\n"
        if mode.startswith("doc "):
            targets += "   Doc-tests tiny\n"
            output += f"running 1 test{label}\n"
            if not seed or mode != "doc missing":
                status = "FAILED" if mode == "doc failure" else "ok"
                output += f"test src/lib.rs - Item::new (line 89) ... {status}\n"
                output += "test result: ok.\n"
        return subprocess.CompletedProcess(
            args, 101 if mode in ("always fails", "doc failure") else 0, output, targets
        )

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("clean", "passed"),
        ("wrong seed", "not_run"),
        ("no seed", "not_run"),
        ("same order", "not_run"),
        ("one unchanged", "not_run"),
        ("baseline ignored", "review"),
        ("baseline missing", "review"),
        ("doc failure", "failed"),
        ("doc missing", "not_run"),
        ("missing", "not_run"),
        ("rejected", "not_run"),
        ("baseline timeout", "not_run"),
        ("timeout", "review"),
        ("one skipped", "review"),
        ("single nonzero", "review"),
        ("unread", "not_run"),
        ("duplicate", "not_run"),
        ("lost ignored target", "not_run"),
        ("lost empty target", "not_run"),
        ("always fails", "failed"),
        ("missing test", "review"),
        ("all skipped", "not_run"),
    ],
)
def test_pinned_toolchain_and_reliable_order_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, status: str
) -> None:
    calls = _fake_cargo(monkeypatch, mode)
    record = _record(_project(tmp_path, CLEAN))
    assert record["status"] == status, record
    if mode == "one unchanged":
        assert "tests/second.rs" in record["not_run_reason"]
        assert "src/lib.rs" not in record["not_run_reason"]
    if mode == "doc failure":
        assert (
            "Doc-tests tiny::src/lib.rs - Item::new (line 89)" in record["findings"][0]["evidence"]
        )
    if mode.startswith("baseline ") and mode != "baseline timeout":
        assert "src/lib.rs::third" in record["findings"][0]["evidence"]
        assert "--shuffle-seed" not in record["findings"][0]["verify"]
    if mode == "missing":
        assert calls == [] and "nightly-2026-12-15" in record["not_run_reason"]
    if status == "review":
        assert record["findings"][0]["rule_id"] == "flakiness.does_not_finish"
        assert "rustup run nightly-2026-12-15 cargo test" in record["findings"][0]["verify"]
    if mode == "always fails":
        assert record["findings"][0]["rule_id"] == "flakiness.always_fails"
    if mode == "clean":
        assert len(calls) == 1 + len(shuffled.SEEDS)
        assert "--shuffle-seed" not in calls[0]
        assert all("--test-threads=1" in call for call in calls)
        for step, args in zip(record["tool_runs"], calls, strict=True):
            assert step["command"] == args
            command = Path(step["stdout"]).read_text().splitlines()[0]
            replay = shlex.split(command, posix=os.name != "nt")
            assert "RUST_TEST_SHUFFLE_SEED" in replay
            flags = [arg.partition("=")[2] for arg in replay if arg.startswith("RUSTFLAGS=")]
            assert flags == ["-Dwarnings"]


def test_a_test_printing_a_nested_header_cannot_hide_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_cargo(monkeypatch, "nested output")
    record = _record(_project(tmp_path, CLEAN))
    assert record["status"] == "review"
    assert record["findings"][0]["rule_id"] == "flakiness.flaky_test"


def test_relative_evidence_is_outside_the_crate_in_both_execution_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _fake_cargo(monkeypatch, "clean")
    root = _project(tmp_path, CLEAN)
    suite = Suite("rust", ".", ("cargo test",), env=(("RUSTFLAGS", "-Dwarnings"),))
    evidence = Path("proof")
    runner, why = shuffled.cargo_runner(root, suite, evidence)
    assert runner, why
    result = shuffled.run_shuffled("cargo", root, evidence / "runs", run_tests=runner)
    for run in result.runs:
        assert f"CARGO_TARGET_DIR={tmp_path.resolve() / 'proof/target'}" in run["command"]
        assert "CARGO_TERM_COLOR=never" in run["command"]


def test_an_active_stable_cannot_be_a_shuffle_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(OPT_IN, raising=False)

    def stable(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv == ["rustc", "--version"]
        assert kwargs["env"]["RUSTUP_AUTO_INSTALL"] == "0"
        return subprocess.CompletedProcess(argv, 0, "rustc 1.100.1 (stable)", "")

    monkeypatch.setattr(subprocess, "run", stable)
    record = _record(_project(tmp_path, CLEAN))
    assert record["status"] == "not_run"
    assert "nightly" in record["not_run_reason"] and not record["tool_runs"]


def test_an_unlocked_real_crate_is_not_rewritten(tmp_path: Path) -> None:
    if not _nightly():
        pytest.skip("needs an active Rust nightly")
    root = _project(tmp_path, CLEAN)
    (root / "Cargo.lock").unlink()
    record = _record(root)
    assert record["status"] == "not_run" and "lock" in record["not_run_reason"]
    assert not (root / "Cargo.lock").exists()
    assert not (root / "target").exists()


def test_no_execution_order_is_claimed_from_reordered_binaries_alone() -> None:
    first = {"a::x": "passed", "a::y": "passed", "b::x": "passed"}
    later = {"b::x": "passed", "a::x": "passed", "a::y": "passed"}
    assert shuffled.cargo_order_problem(
        shuffled.ShuffledRuns("cargo", runs=[{"outcomes": first}, {"outcomes": later}])
    )


def test_unresolved_suite_is_not_hidden_by_a_rust_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_cargo(monkeypatch, "clean")
    record = _record(_project(tmp_path, CLEAN), Suite("dotnet", ".", ("dotnet test",)))
    assert record["status"] == "not_run"
    assert "dotnet" in record["not_run_reason"] and not calls


@pytest.mark.parametrize("target", ["lib dir/custom name.rs", "lib dir/custom name"])
def test_captured_test_prints_are_not_cargo_targets(target: str) -> None:
    from sdetkit.rust_tests import merge_streams, read_cargo_failures, read_cargo_output

    stderr = f"Running unittests {target} (target dir/one)\n"
    stdout = (
        "running 1 test (shuffle seed: 31)\ntest first ... FAILED\n"
        "failures:\n\n---- first stdout ----\nRunning cleanup\n"
        "test first ... ok\n\nfailures:\n    first\n"
    )
    merged = merge_streams(stderr, stdout)
    name = f"{target}::first"
    assert read_cargo_output(merged) == {name: "failed"}
    assert "Running cleanup" in read_cargo_failures(merged)[name]


def test_windows_replay_does_not_need_posix_env_or_change_the_callers_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "workspace with spaces"
    folder.mkdir()
    check = folder / "probe.py"
    check.write_text(
        "import os, sys\n"
        "print(os.environ['RUSTFLAGS'], os.environ.get('RUST_TEST_SHUFFLE_SEED'), sys.argv[1:])\n"
    )
    monkeypatch.setenv("RUST_TEST_SHUFFLE_SEED", "555")
    command = shuffled.cargo_replay(
        [sys.executable, "probe.py", "--shuffle-seed", "31"],
        folder.name,
        {"RUSTFLAGS": "-D warnings"},
        ["RUST_TEST_SHUFFLE_SEED"],
        windows=True,
    )
    assert "env -u" not in command
    replay = shlex.split(command) if os.name != "nt" else command
    proc = subprocess.run(
        replay, cwd=tmp_path, text=True, capture_output=True, check=True, timeout=5
    )
    assert proc.stdout.strip() == "-D warnings None ['--shuffle-seed', '31']"
    assert os.environ["RUST_TEST_SHUFFLE_SEED"] == "555"


@pytest.mark.parametrize(
    ("args", "selection"),
    [
        ("-- --include-ignored", "--include-ignored"),
        ("-- --ignored", "--ignored"),
        ("--locked --all-features", "--all-features"),
        ("--features=slow", "--features"),
        ("-Fslow", "-F"),
        ("--workspace", "--workspace"),
        ("--test extra", "--test"),
        ("--locked -- --nocapture", ""),
    ],
)
def test_a_standard_shuffle_cannot_cover_an_extended_ci_suite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: str, selection: str
) -> None:
    root = _project(tmp_path, CLEAN + "#[test] #[ignore] fn extra() { panic!(); }\n")
    workflow = root / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "name: Test\non: push\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n"
        f"      - run: cargo test {args}\n"
    )
    model = build_repo_model(root)
    assert model.ci_files and len(model.test_suites) == 1
    calls = _fake_cargo(monkeypatch, "clean")
    record = flakiness.run(model, lanes.LaneContext(root, tmp_path / "evidence"))
    if selection:
        assert record["status"] == "not_run" and not calls
        assert selection in record["not_run_reason"]
    else:
        assert record["status"] == "passed" and calls
