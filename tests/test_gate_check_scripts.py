"""gate fast runs a JavaScript/TypeScript project's own lint, format and type-check scripts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import repo_model
from sdetkit.gates import gate, gate_config


def _package(root: Path, scripts: dict[str, str], rel: str = ".", **fields: Any) -> None:
    folder = root / rel
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"name": "shop", "version": "1.0.0", "scripts": scripts, **fields}
    (folder / "package.json").write_text(json.dumps(manifest), encoding="utf-8")


def _checks(root: Path) -> dict[str, tuple[str, str]]:
    model = repo_model.build_repo_model(root)
    return {
        check.step_id: (check.command, check.working_directory) for check in model.check_scripts
    }


# commander.js's scripts, as its package.json has them.
COMMANDER = {
    "check": "npm run check:type && npm run check:lint && npm run check:format",
    "check:format": "prettier --check .",
    "check:lint": "eslint .",
    "check:type": "npm run check:type:js && npm run check:type:ts",
    "check:type:ts": "tsd && tsc -p tsconfig.ts.json",
    "check:type:js": "tsc -p tsconfig.js.json",
    "fix": "npm run fix:lint && npm run fix:format",
    "fix:format": "prettier --write .",
    "fix:lint": "eslint --fix .",
    "test": "npm run check:type:ts && npm run test-all",
    "test-all": "node --test",
}


def test_the_model_reads_a_project_s_own_check_scripts(tmp_path: Path) -> None:
    _package(tmp_path, COMMANDER)
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")

    assert _checks(tmp_path) == {
        "lint:javascript_typescript": ("npm run check:lint", "."),
        "format:javascript_typescript": ("npm run check:format", "."),
        "types:javascript_typescript": ("npm run check:type", "."),
    }


@pytest.mark.parametrize(
    "scripts",
    [
        {"lint": "eslint --fix ."},
        {"lint": "prettier --write . && eslint ."},
        {"lint": "tsc -w"},
        {"lint": "tsc --watch"},
        {"lint": "npm run lint:js", "lint:js": "eslint . --fix"},
        {"lint": "run-s lint:*", "lint:js": "eslint .", "lint:css": "stylelint --fix '**/*.css'"},
    ],
    ids=["fix", "write", "w", "watch", "calls-a-fixer", "glob-reaches-a-fixer"],
)
def test_a_script_that_changes_files_or_never_ends_is_not_a_check(
    tmp_path: Path, scripts: dict[str, str]
) -> None:
    _package(tmp_path, scripts)

    assert _checks(tmp_path) == {}


def test_the_next_name_is_tried_when_the_first_changes_files(tmp_path: Path) -> None:
    _package(
        tmp_path,
        {
            "lint": "eslint . --fix",
            "lint:check": "eslint . --fix-dry-run",
            "format": "prettier --write .",
            "typecheck": "tsc --noEmit --watchAll=false",
        },
    )

    assert _checks(tmp_path) == {
        "lint:javascript_typescript": ("npm run lint:check", "."),
        "types:javascript_typescript": ("npm run typecheck", "."),
    }


def test_scripts_run_with_the_workspace_s_package_manager(tmp_path: Path) -> None:
    _package(tmp_path, {"lint": "eslint ."})
    (tmp_path / "yarn.lock").write_text("", encoding="utf-8")
    _package(tmp_path, {"typecheck": "tsc"}, rel="web")
    _package(tmp_path, {"typecheck": "tsc"}, rel="api", packageManager="pnpm@9.1.0")

    assert _checks(tmp_path) == {
        "lint:javascript_typescript": ("yarn run lint", "."),
        "types:javascript_typescript:api": ("pnpm run typecheck", "api"),
        "types:javascript_typescript:web": ("yarn run typecheck", "web"),
    }


def _gate_fast(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    *args: str,
    failing: str = "",
    output: str = "",
    installed: bool = True,
) -> tuple[int, dict[str, Any], list[tuple[list[str], Path]]]:
    calls: list[tuple[list[str], Path]] = []

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        calls.append((cmd, cwd))
        rc = 1 if failing and failing in cmd else 0
        stdout = output.replace("{root}", str(cwd)) if rc else ""
        return {"cmd": cmd, "rc": rc, "ok": rc == 0, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name: f"/usr/bin/{name}" if installed else None
    )
    code = gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json", *args])
    return code, json.loads(capsys.readouterr().out), calls


def _shop(root: Path, *, dependencies: bool = False) -> Path:
    fields: dict[str, Any] = {"devDependencies": {"eslint": "^9.0.0"}} if dependencies else {}
    _package(root, COMMANDER, **fields)
    (root / "package-lock.json").write_text("{}", encoding="utf-8")
    return root


def test_gate_fast_runs_the_check_scripts_before_the_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, calls = _gate_fast(monkeypatch, capsys, _shop(tmp_path))

    assert code == 0
    assert [cmd for cmd, _ in calls] == [
        ["npm", "run", "check:lint"],
        ["npm", "run", "check:format"],
        ["npm", "run", "check:type"],
        ["npm", "test"],
    ]
    assert {cwd for _, cwd in calls} == {tmp_path.resolve()}
    steps = {step["id"]: step for step in payload["steps"]}
    assert steps["lint:javascript_typescript"]["script"] == "check:lint"
    assert payload["verdict"]["decision"] == "SHIP"


def test_a_failing_check_script_blocks_and_names_its_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, _ = _gate_fast(monkeypatch, capsys, _shop(tmp_path), failing="check:lint")

    assert code == 2
    assert payload["failed_steps"] == ["lint:javascript_typescript"]
    assert payload["next_action"]["next_command"] == "npm run check:lint"
    assert payload["verdict"]["decision"] == "NO_SHIP"


# What `npm run check:lint` printed on commander.js with an unused variable planted.
ESLINT_OUTPUT = """
> commander@15.1.0 check:lint
> eslint .


{root}/lib/option.js
  379:7  error  'plantedUnused' is assigned a value but never used  @typescript-eslint/no-unused-vars

\u2716 1 problem (1 error, 0 warnings)

"""


def test_a_failing_lint_step_names_the_error_and_keeps_the_project_s_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, payload, _ = _gate_fast(
        monkeypatch, capsys, _shop(tmp_path), failing="check:lint", output=ESLINT_OUTPUT
    )

    assert payload["next_action"]["classification"] == "lint"
    assert payload["next_action"]["first_failure"].endswith(
        "lib/option.js:379:7 error 'plantedUnused' is assigned a value but never used "
        "(@typescript-eslint/no-unused-vars)"
    )
    assert payload["next_action"]["affected_file"] == "lib/option.js"
    assert payload["next_action"]["next_command"] == "npm run check:lint"


def test_a_check_in_a_workspace_runs_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _package(tmp_path, {"typecheck": "tsc --noEmit"}, rel="web")

    code, payload, calls = _gate_fast(monkeypatch, capsys, tmp_path, failing="typecheck")

    assert calls == [(["npm", "run", "typecheck"], tmp_path.resolve() / "web")]
    assert payload["failed_steps"] == ["types:javascript_typescript:web"]
    assert payload["next_action"]["next_command"] == "cd web && npm run typecheck"


def test_checks_whose_dependencies_are_not_installed_do_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, calls = _gate_fast(monkeypatch, capsys, _shop(tmp_path, dependencies=True))

    assert [cmd for cmd, _ in calls] == [["npm", "test"]]
    skipped = {item["id"]: item["reason"] for item in payload["skipped_steps"]}
    reason = "its dependencies are not installed (no node_modules): run npm install"
    assert skipped["lint:javascript_typescript"] == reason
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert f"lint:javascript_typescript did not run: {reason}" in payload["verdict"]["reasons"]


@pytest.mark.parametrize("installed_in", [".", "..", ".pnp.cjs"])
def test_installed_dependencies_are_found_where_node_finds_them(
    installed_in: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _package(tmp_path, {}, workspaces=["web"])
    _package(tmp_path, {"lint": "eslint ."}, rel="web", devDependencies={"eslint": "^9"})
    if installed_in == ".pnp.cjs":
        (tmp_path / ".pnp.cjs").write_text("", encoding="utf-8")
    else:
        (tmp_path / "web" / installed_in / "node_modules").mkdir()

    _, payload, calls = _gate_fast(monkeypatch, capsys, tmp_path)

    assert [cmd for cmd, _ in calls] == [["npm", "run", "lint"]]
    assert payload["verdict"]["decision"] == "SHIP"


def test_a_check_whose_package_manager_is_missing_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, payload, calls = _gate_fast(monkeypatch, capsys, _shop(tmp_path), installed=False)

    assert calls == []
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert (
        "types:javascript_typescript did not run: npm is not installed"
        in (payload["verdict"]["reasons"])
    )


@pytest.mark.parametrize(
    ("flags", "ran"),
    [
        (("--skip", "lint"), ["check:format", "check:type", "test"]),
        (("--skip", "format,types,tests"), ["check:lint"]),
        (("--only", "types"), ["check:type"]),
        (("--profile", "adoption"), []),
    ],
)
def test_check_scripts_are_selected_by_kind(
    flags: tuple[str, ...],
    ran: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, calls = _gate_fast(monkeypatch, capsys, _shop(tmp_path), *flags)

    assert [cmd[-1] for cmd, _ in calls if cmd[0] == "npm"] == ran


def test_the_step_list_names_the_check_kinds(capsys: pytest.CaptureFixture[str]) -> None:
    assert gate.main(["fast", "--list-steps"]) == 0

    steps = capsys.readouterr().out.split()
    assert steps[steps.index("pytest") :] == ["pytest", "lint", "format", "types", "tests"]


def test_a_failing_suite_in_a_subfolder_keeps_its_own_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc" / "go.mod").write_text("module example.com/svc\n\ngo 1.21\n", "utf-8")
    output = (
        "--- FAIL: TestAdd (0.00s)\n    add_test.go:9: got 3, want 4\n"
        "FAIL\nFAIL\texample.com/svc\t0.002s\n"
    )

    _, payload, _ = _gate_fast(monkeypatch, capsys, tmp_path, failing="test", output=output)

    assert payload["failed_steps"] == ["tests:go:svc"]
    assert payload["next_action"]["classification"] == "test"
    assert payload["next_action"]["next_command"] == "cd svc && go test -json -count=1 ./..."
