"""Workspace shuffle evidence identifies a package as well as a test binary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes
from sdetkit.front_door import flakiness, shuffled
from sdetkit.repo_model import build_repo_model

_CLEAN = """#[test] fn first() {}
#[test] fn second() {}
"""
_LEAK = """use std::sync::atomic::{AtomicBool, Ordering};
static SEEN: AtomicBool = AtomicBool::new(false);
#[test] fn first() { assert!(!SEEN.load(Ordering::Relaxed)); }
#[test] fn second() { SEEN.store(true, Ordering::Relaxed); }
"""


def _workspace(directory: Path, *commands: str, virtual: bool = False) -> Path:
    root = directory / "work space"
    crates = (
        [("crates/core", "core_a"), ("crates/client", "client")]
        if virtual
        else [(".", "app"), ("tests/client", "client")]
    )
    lock = "version = 3\n"
    for folder, name in crates:
        crate = root / folder
        (crate / "src").mkdir(parents=True)
        package = f'name = "{name}"\nversion = "0.1.0"\n'
        (crate / "Cargo.toml").write_text(f'[package]\n{package}edition = "2021"\n')
        (crate / "src/lib.rs").write_text(_CLEAN)
        lock += f"\n[[package]]\n{package}"
    with (root / "Cargo.toml").open("a") as f:
        members = '"crates/*"' if virtual else '"tests/client"'
        f.write(f'[workspace]\nresolver = "2"\nmembers = [{members}]\n')
    (root / "Cargo.lock").write_text(lock)
    ci = root / ".github/workflows/tests.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text(
        "name: Rust\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        + "".join(f"      - run: {cmd}\n" for cmd in commands)
    )
    return root


def _nightly() -> None:
    pinned = os.getenv("SDETKIT_RUST_SHUFFLE_TOOLCHAIN")
    prefix = ["rustup", "run", pinned] if pinned else []
    if not shutil.which("cargo") or not shutil.which(prefix[0] if prefix else "rustc"):
        pytest.skip("needs Rust nightly")
    version = subprocess.run(
        [*prefix, "rustc", "--version"],
        check=False,
        text=True,
        capture_output=True,
        timeout=20,
        env={**os.environ, "RUSTUP_AUTO_INSTALL": "0"},
    )
    if "-nightly" not in version.stdout:
        pytest.skip("needs Rust nightly")


def _lane(root: Path) -> dict[str, Any]:
    model = build_repo_model(root)
    result = flakiness.run(model, lanes.LaneContext(root, root.parent / "evidence"))
    assert lanes.validate_lane(result, project_root=root) == []
    return result


@pytest.mark.parametrize(
    ("member", "expected"),
    [
        (_CLEAN, "passed"),
        (_LEAK, "review"),
        (_CLEAN.replace("fn first() {}", "fn first() { panic!(); }"), "failed"),
    ],
    ids=["clean", "intermittent", "broken"],
)
def test_workspace_member_with_same_named_tests_has_independent_orders(
    tmp_path: Path, member: str, expected: str
) -> None:
    _nightly()
    root = _workspace(tmp_path, "cargo test --workspace")
    (root / "tests/client/src/lib.rs").write_text(member)
    lock = (root / "Cargo.lock").read_bytes()
    result = _lane(root)
    assert result["status"] == expected, result
    tests = [run for run in result["tool_runs"] if "test" in run["command"]]
    assert len(tests) == 1 + len(shuffled.SEEDS)
    for run in tests:
        assert "--workspace" in run["command"] and "--locked" in run["command"]
        assert "--offline" in run["command"]
        xml = Path(run["stdout"]).with_suffix(".xml").read_text()
        assert xml.count('name="first"') == xml.count('name="second"') == 2
        assert "client" in xml and "app" in xml
    if expected != "passed":
        [finding] = result["findings"]
        assert "--workspace" in finding["verify"]
        assert "client" in str(finding) and "::first" in str(finding)
        assert finding["rule_id"] == (
            "flakiness.flaky_test" if expected == "review" else "flakiness.always_fails"
        )
    assert lock == (root / "Cargo.lock").read_bytes()
    assert not (root / "target").exists()


def test_virtual_workspace_runs_every_member_from_its_manifest(tmp_path: Path) -> None:
    _nightly()
    root = _workspace(tmp_path, "cargo test", virtual=True)
    record = _lane(root)
    assert record["status"] == "passed", record
    [first, *_] = [run for run in record["tool_runs"] if "test" in run["command"]]
    assert "--workspace" not in first["command"]
    xml = Path(first["stdout"]).with_suffix(".xml").read_text()
    assert "client" in xml and "core_a" in xml


def test_plain_and_whole_workspace_runs_cannot_overwrite_each_other(tmp_path: Path) -> None:
    _nightly()
    record = _lane(_workspace(tmp_path, "cargo test", "cargo test --all"))
    assert record["status"] == "passed", record
    tests = [run for run in record["tool_runs"] if "test" in run["command"]]
    assert len({run["stdout"] for run in tests}) == 2 * (1 + len(shuffled.SEEDS))
    for run in tests:
        xml = Path(run["stdout"]).with_suffix(".xml").read_text()
        assert ("client" in xml) == ("--workspace" in run["command"])


@pytest.mark.parametrize(
    "extra",
    [
        "cargo test --workspace --exclude client",
        "cargo nextest run --workspace",
        "cargo test --features expensive",
        "cargo test -p app",
        "cargo test --workspace ${{ matrix.args }}",
        "cargo test --manifest-path tests/client/Cargo.toml",
    ],
)
def test_restricted_workspace_selection_never_credits_a_plain_shuffle(
    tmp_path: Path, extra: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _workspace(tmp_path, "cargo test --workspace", extra)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("started a test"))
    assert _lane(root)["status"] == "not_run"


def _mock_cargo(root: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    packages = [
        {
            "id": f"package={name}",
            "name": name,
            "manifest_path": str(folder / "Cargo.toml"),
            "targets": [
                {
                    "name": name,
                    "src_path": str(folder / "src/lib.rs"),
                    "test": True,
                    "doctest": False,
                }
            ],
        }
        for name, folder in [("app", root), ("client", root / "tests/client")]
    ]
    monkeypatch.delenv("SDETKIT_RUST_SHUFFLE_TOOLCHAIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, **kw: name)

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["rustc", "--version"]:
            return subprocess.CompletedProcess(args, 0, "rustc 1.102.0-nightly", "")
        if args[:2] == ["cargo", "metadata"]:
            if mode == "metadata failed":
                return subprocess.CompletedProcess(args, 1, "", "cannot resolve")
            metadata = {
                "workspace_root": str(root),
                "workspace_members": [p["id"] for p in packages],
                "workspace_default_members": ["package=app"],
                "packages": packages,
            }
            if mode == "duplicate metadata":
                metadata["workspace_members"].append("package=app")
            if mode == "missing manifest":
                metadata["packages"] = packages[:1]
            if mode == "external source":
                packages[0]["targets"][0]["src_path"] = str(root.parent / "elsewhere.rs")
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        assert args[:2] == ["cargo", "test"] and "--workspace" in args
        seed = args[args.index("--shuffle-seed") + 1] if "--shuffle-seed" in args else ""
        if mode == "timeout":
            raise subprocess.TimeoutExpired(args, 600)
        if mode == "timeout failure":
            raise subprocess.TimeoutExpired(
                args, 600, output=b"running 2 tests\ntest first ... FAILED\n"
            )
        events, stderr, blocks = [], "", ""
        # The compiler may emit artifacts in a different order from test execution.
        for p in packages:
            if p["name"] == "client" and mode == "missing member":
                continue
            executable = root / "binaries" / p["name"]
            source = packages[0] if mode == "duplicate member" else p
            events.append(
                {
                    "reason": "compiler-artifact",
                    "profile": {"test": True},
                    "executable": str(executable),
                    "target": source["targets"][0],
                    "package_id": source["id"],
                }
            )
            stderr += f"Running unittests src/lib.rs ({executable})\n"
            active = p["name"] == "client" and seed == "31"
            label = f" (shuffle seed: {seed})" if seed else ""
            if active and mode == "wrong seed":
                label = " (shuffle seed: 99)"
            tests = ["first", "second"]
            if seed and not (p["name"] == "client" and mode == "unchanged"):
                tests.reverse()
            if active and mode == "duplicate":
                tests[1] = tests[0]
            if active and mode == "empty":
                tests.clear()
            blocks += f"running {len(tests)} tests{label}\n"
            for test in tests:
                status = "ok"
                if active and mode == "skipped":
                    status = "ignored"
                if active and mode == "truncated failure":
                    status = "FAILED"
                blocks += f"test {test} ... {status}\n"
            if active and mode in {"truncated", "truncated failure"}:
                continue
            count = 3 if active and mode == "wrong count" else len(tests)
            blocks += f"test result: ok. {count} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out;\n"
        output = "\n".join(json.dumps(event) for event in reversed(events))
        output += '\n{"reason":"build-finished","success":true}\n' + blocks
        return subprocess.CompletedProcess(args, 0, output, stderr)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("complete", "passed"),
        ("unchanged", "not_run"),
        ("missing member", "not_run"),
        ("duplicate member", "not_run"),
        ("wrong seed", "not_run"),
        ("truncated", "not_run"),
        ("wrong count", "not_run"),
        ("empty", "not_run"),
        ("skipped", "not_run"),
        ("duplicate", "not_run"),
        ("truncated failure", "failed"),
        ("timeout", "not_run"),
        ("timeout failure", "failed"),
        ("duplicate metadata", "not_run"),
        ("metadata failed", "not_run"),
        ("missing manifest", "not_run"),
        ("external source", "not_run"),
    ],
)
def test_incomplete_workspace_evidence_cannot_qualify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, status: str
) -> None:
    root = _workspace(tmp_path, "cargo test --workspace")
    _mock_cargo(root, monkeypatch, mode)
    record = _lane(root)
    assert record["status"] == status, record
    if mode in {"truncated failure", "timeout failure"}:
        assert "FAILED" in record["findings"][0]["evidence"]
    if mode == "unchanged":
        assert "client" in record["not_run_reason"]


@pytest.mark.parametrize("nested", [True, False], ids=["nested", "bom"])
def test_manifest_workspaces_without_a_ci_selection_keep_hidden_members(
    tmp_path: Path,
    nested: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sdetkit import doctor
    from sdetkit.gates import gate

    _nightly()
    root = _workspace(tmp_path, "cargo test")
    member = root / "tests/client"
    (member / "src/lib.rs").write_text("#[test] fn first() { panic!(); }\n#[test] fn second() {}\n")
    if nested:
        (root / "tests").rename(root / "deps")
        manifest = root / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace("tests/client", "deps/client"))
        root = tmp_path
    else:
        manifest = root / "Cargo.toml"
        manifest.write_text(manifest.read_text(), encoding="utf-8-sig")
    monkeypatch.chdir(root)
    monkeypatch.delenv("SDETKIT_DOCTOR_NO_TOOLS", raising=False)
    result = _lane(root)
    assert result["status"] == "failed"
    assert "client" in str(result["findings"])
    for main, args in (
        (gate.main, ["fast", "--only", "tests"]),
        (doctor.main, ["--no-workspace"]),
    ):
        rc = main([*args, "--format", "json"])
        report = json.loads(capsys.readouterr().out)
        assert (rc, report["verdict"]["decision"]) == (2, "NO_SHIP")
        assert "--workspace" in json.dumps(report)


def test_unreadable_workspace_does_not_default_to_a_single_crate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _workspace(tmp_path, "cargo test")
    (root / "Cargo.toml").write_text("[workspace\n")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("ran the default selection")
    )
    assert _lane(root)["status"] == "not_run"


@pytest.mark.parametrize("broken", [False, True])
def test_python_sibling_preserves_the_whole_cargo_selection(tmp_path: Path, broken: bool) -> None:
    _nightly()
    root = _workspace(tmp_path, "cargo test --workspace")
    (root / "test_math.py").write_text("def test_add(): assert 3 + 2 == 5\n")
    if broken:
        (root / "tests/client/src/lib.rs").write_text(
            _CLEAN.replace("fn first() {}", "fn first() { panic!(); }")
        )
    result = _lane(root)
    assert result["status"] == ("failed" if broken else "passed"), result
    runs = result["tool_runs"]
    assert sum("pytest" in r for r in runs) == 1
    assert sum("--workspace" in r["command"] for r in runs) == 1 + len(shuffled.SEEDS)
    if broken:
        [finding] = result["findings"]
        assert "client" in str(finding)
        assert "--workspace" in finding["verify"]
