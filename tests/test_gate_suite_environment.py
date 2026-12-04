"""gate fast reads a suite that could not run against the code as NOT_RUN, naming the cause."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit.gates import gate, gate_config

# What cargo 1.75 printed for dtolnay/semver, whose dependencies need edition 2024.
CARGO_TOO_OLD = """\
    Updating crates.io index
 Downloading crates ...
  Downloaded clap_lex v1.1.2
error: failed to parse manifest at `/home/u/.cargo/registry/src/index.crates.io-6f17d22bba15001f/clap_lex-1.1.2/Cargo.toml`

Caused by:
  feature `edition2024` is required

  The package requires the Cargo feature called `edition2024`, but that feature is not stabilized in this version of Cargo (1.75.0).
  Consider trying a more recent nightly release.
"""

CARGO_OFFLINE = """\
    Updating crates.io index
warning: spurious network error (3 tries remaining): [6] Could not resolve host: index.crates.io
error: failed to get `serde` as a dependency of package `shop v0.1.0 (/repo/svc)`
"""

CARGO_TEST_FAILS = """\
running 1 test
test tests::adds ... FAILED

failures:

---- tests::adds stdout ----
thread 'tests::adds' panicked at src/lib.rs:9:9:
assertion `left == right` failed
  left: 3
 right: 4

test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out
error: test failed, to rerun pass `--lib`
"""

GO_OFFLINE = """\
go: downloading github.com/google/uuid v1.6.0
go: github.com/google/uuid@v1.6.0: Get "https://proxy.golang.org/github.com/google/uuid/@v/v1.6.0.mod": dial tcp: lookup proxy.golang.org: no such host
"""

GO_TOO_OLD = "go: go.mod requires go >= 1.23 (running go 1.21.5; GOTOOLCHAIN=local)\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _crate(root: Path, rel: str = ".") -> Path:
    return _write(
        root,
        {
            f"{rel}/Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n',
            f"{rel}/src/lib.rs": "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
        },
    )


def _module(root: Path, rel: str = ".") -> Path:
    return _write(
        root,
        {
            f"{rel}/go.mod": "module example.com/shop\n\ngo 1.23\n",
            f"{rel}/add.go": "package shop\n\nfunc Add(a, b int) int { return a + b }\n",
        },
    )


def _gate_fast(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    outputs: dict[str, tuple[int, str]],
) -> tuple[int, dict[str, Any]]:
    """gate fast with each suite's run faked: `outputs` maps a working directory to the exit
    code and stderr of the suite run there."""

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        rel = Path(cwd).resolve().relative_to(root.resolve()).as_posix()
        rc, stderr = outputs.get(rel, (0, ""))
        return {"cmd": cmd, "rc": rc, "ok": rc == 0, "stdout": "", "stderr": stderr}

    monkeypatch.setattr(gate, "_run", fake_run)
    monkeypatch.setattr(gate_config.shutil, "which", lambda name: f"/usr/bin/{name}")
    code = gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def test_a_cargo_too_old_for_the_dependencies_is_not_run_naming_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = _gate_fast(monkeypatch, capsys, _crate(tmp_path), {".": (101, CARGO_TOO_OLD)})

    reason = (
        "cargo 1.75.0 is too old for the project or its dependencies: "
        "feature `edition2024` is required"
    )
    assert code == 2
    assert payload["failed_steps"] == ["tests:rust"]
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"] == [
        f"tests:rust did not run against this repository: {reason}"
    ]
    assert payload["next_action"] == {
        "decision": "NOT_RUN",
        "classification": "environment",
        "first_failure": reason,
        "affected_file": "",
        "next_command": "rustup update && python -m sdetkit gate fast",
        "authority": "review-first",
    }


def test_cargo_that_cannot_download_fetches_in_the_crate_s_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _crate(tmp_path, "svc")

    _, payload = _gate_fast(monkeypatch, capsys, root, {"svc": (101, CARGO_OFFLINE)})

    assert payload["verdict"]["decision"] == "NOT_RUN"
    card = payload["next_action"]
    assert card["first_failure"] == (
        "cargo could not download the dependencies: warning: spurious network error "
        "(3 tries remaining): [6] Could not resolve host: index.crates.io"
    )
    assert card["next_command"] == "(cd svc && cargo fetch) && python -m sdetkit gate fast"


@pytest.mark.parametrize(
    ("stderr", "first_failure", "next_command"),
    [
        (
            GO_OFFLINE,
            "go could not download the modules: go: github.com/google/uuid@v1.6.0: Get "
            '"https://proxy.golang.org/github.com/google/uuid/@v/v1.6.0.mod": dial tcp: '
            "lookup proxy.golang.org: no such host",
            "go mod download && python -m sdetkit gate fast",
        ),
        (
            GO_TOO_OLD,
            "go 1.21.5 is older than the go 1.23 that go.mod requires",
            "install go 1.23 or newer, then: python -m sdetkit gate fast",
        ),
    ],
)
def test_a_go_toolchain_or_module_problem_is_not_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stderr: str,
    first_failure: str,
    next_command: str,
) -> None:
    _, payload = _gate_fast(monkeypatch, capsys, _module(tmp_path), {".": (1, stderr)})

    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["next_action"]["classification"] == "environment"
    assert payload["next_action"]["first_failure"] == first_failure
    assert payload["next_action"]["next_command"] == next_command


def test_a_failing_cargo_test_is_still_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = _gate_fast(
        monkeypatch, capsys, _crate(tmp_path), {".": (101, CARGO_TEST_FAILS)}
    )

    assert code == 2
    assert payload["verdict"]["decision"] == "NO_SHIP"
    step = next(step for step in payload["steps"] if step["id"] == "tests:rust")
    assert "environment_problem" not in step
    assert payload["next_action"]["classification"] == "test"
    assert payload["next_action"]["affected_file"] == "src/lib.rs"


def test_a_failing_test_that_prints_a_download_error_is_still_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = CARGO_TEST_FAILS.replace(
        "assertion `left == right` failed", "client error: failed to fetch https://shop.test/cart"
    )

    _, payload = _gate_fast(monkeypatch, capsys, _crate(tmp_path), {".": (101, output)})

    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert payload["next_action"]["classification"] == "test"


def test_a_failing_test_outranks_a_suite_that_could_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _module(_crate(tmp_path, "core"), "api")

    _, payload = _gate_fast(
        monkeypatch,
        capsys,
        root,
        {"core": (101, CARGO_TEST_FAILS), "api": (1, GO_OFFLINE)},
    )

    assert sorted(payload["failed_steps"]) == ["tests:go:api", "tests:rust:core"]
    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert payload["next_action"]["decision"] == "NO-SHIP"
    assert payload["next_action"]["classification"] == "test"
    steps = {step["id"]: step for step in payload["steps"]}
    assert steps["tests:go:api"]["environment_problem"].startswith(
        "go could not download the modules:"
    )
    assert "environment_problem" not in steps["tests:rust:core"]
