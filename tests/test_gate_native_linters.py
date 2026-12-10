"""`gate fast` runs Go's and Rust's linters when the project lints with them.

It runs the repository's own checks, so a linter runs only when the project uses it:
- Go: `go vet ./...` when the CI runs `go vet` or `golangci-lint`, or a `.golangci.*` config
  exists (go vet ships with Go; golangci-lint runs it by default).
- Rust: `cargo clippy --all-targets` when the CI runs clippy or a `clippy.toml` exists, with
  `-- -D warnings` when the CI treats warnings as errors. Without the clippy component the step
  cannot run, and says so, never reading as a failure of the code.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit import repo_model
from sdetkit.gates import gate_config


def _ci(root: Path, *runs: str) -> None:
    steps = "".join(f"      - run: {run}\n" for run in runs)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n" + steps,
        encoding="utf-8",
    )


def _go(root: Path) -> Path:
    (root / "go.mod").write_text("module example.com/app\n\ngo 1.21\n", encoding="utf-8")
    (root / "app.go").write_text("package app\n", encoding="utf-8")
    (root / "app_test.go").write_text(
        'package app\n\nimport "testing"\n\nfunc TestX(t *testing.T) {}\n', encoding="utf-8"
    )
    return root


def _rust(root: Path) -> Path:
    (root / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n', encoding="utf-8"
    )
    (root / "src").mkdir()
    (root / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    return root


def _lint(root: Path) -> dict[str, str]:
    model = repo_model.build_repo_model(root)
    return {c.step_id: c.command for c in model.check_scripts if c.kind == "lint"}


@pytest.mark.parametrize("run", ["go vet ./...", "golangci-lint run ./..."])
def test_go_vet_runs_when_the_ci_lints_go(tmp_path: Path, run: str) -> None:
    _ci(_go(tmp_path), "go test ./...", run)

    assert _lint(tmp_path) == {"lint:go": "go vet ./..."}


def test_go_vet_runs_when_a_golangci_config_exists(tmp_path: Path) -> None:
    _go(tmp_path)
    (tmp_path / ".golangci.yml").write_text("linters:\n  enable: [govet]\n", encoding="utf-8")

    assert _lint(tmp_path) == {"lint:go": "go vet ./..."}


def test_a_go_project_that_does_not_lint_gets_no_lint_step(tmp_path: Path) -> None:
    _ci(_go(tmp_path), "go test ./...")

    assert _lint(tmp_path) == {}


def test_clippy_runs_as_the_ci_runs_it(tmp_path: Path) -> None:
    _ci(_rust(tmp_path), "cargo test", "cargo clippy --all-targets -- -D warnings")

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets -- -D warnings"}


def test_clippy_without_denied_warnings_reports_only_errors(tmp_path: Path) -> None:
    _rust(tmp_path)
    (tmp_path / "clippy.toml").write_text('msrv = "1.70"\n', encoding="utf-8")

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets"}


def test_a_rust_project_that_does_not_lint_gets_no_lint_step(tmp_path: Path) -> None:
    _ci(_rust(tmp_path), "cargo test")

    assert _lint(tmp_path) == {}


def test_without_the_clippy_component_the_step_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ci(_rust(tmp_path), "cargo clippy")
    [check] = [c for c in repo_model.build_repo_model(tmp_path).check_scripts if c.kind == "lint"]
    monkeypatch.setattr(gate_config.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(gate_config, "_clippy_installed", lambda root: False)

    plan = gate_config.plan_check(tmp_path, check)

    assert plan.skip_reason == "clippy is not installed: rustup component add clippy"


def test_go_vet_needs_only_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ci(_go(tmp_path), "go vet ./...")
    [check] = [c for c in repo_model.build_repo_model(tmp_path).check_scripts if c.kind == "lint"]
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "go" else None
    )

    assert gate_config.plan_check(tmp_path, check).args == ("go vet ./...",)
