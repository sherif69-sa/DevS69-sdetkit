"""Root and sibling checks cannot stand in for a workspace's Python tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, doctor_tools, repo_model
from sdetkit.gates import gate


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _reports(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    monkeypatch.chdir(root)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    fast_rc = gate.main(["fast", "--skip", "doctor,secrets", "--format", "json"])
    fast = json.loads(capsys.readouterr().out)
    doctor_rc = doctor.main(["--no-workspace", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    for rc, result in ((fast_rc, fast), (doctor_rc, report)):
        assert rc == (2 if result["verdict"]["decision"] in ("NO_SHIP", "NOT_RUN") else 0)
    return fast, report


@pytest.mark.skipif(
    not all(shutil.which(exe) for exe in ("node", "npm", "go")), reason="needs Node, npm and Go"
)
def test_passing_go_and_node_do_not_hide_a_nested_pytest_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test"}}')
    _write(tmp_path, "web/ok.test.js", "require('node:test')('ok', () => {});\n")
    _write(tmp_path, "core/go.mod", "module example.com/core\n\ngo 1.21\n")
    _write(
        tmp_path,
        "core/core_test.go",
        'package core\nimport "testing"\nfunc TestCore(t *testing.T) {}\n',
    )
    _write(
        tmp_path,
        "services/api/pyproject.toml",
        '[tool.pytest.ini_options]\ntestpaths = ["checks"]\npython_files = ["spec_*.py"]\n',
    )
    _write(tmp_path, "services/api/version.py", "current = 1\n")
    _write(
        tmp_path,
        "services/api/checks/spec_version.py",
        "import version\n\ndef test_version():\n    assert version.current == 2\n",
    )
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NO_SHIP", "NO_SHIP")
    assert fast["failed_steps"] == ["tests:python:services/api"]
    [finding] = report["findings"]
    assert finding["location"]["file"] == "services/api/checks/spec_version.py"
    assert "test_version" in json.dumps(fast["steps"])
    _write(tmp_path, "services/api/version.py", "current = 2\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("SHIP", "SHIP")
    expected = {"tests:python:services/api", "tests:go:core", "tests:javascript_typescript:web"}
    assert {step["id"] for step in fast["steps"] if step["ok"]} == expected
    assert {run["tool"] for run in report["tool_runs"] if run["status"] == "passed"} >= expected
    assert "workspace" in gate._suite_reuse_problem(fast, tmp_path)


@pytest.mark.parametrize(
    "name,config",
    [
        ("pytest.ini", ""),
        (".pytest.ini", "[pytest]\n"),
        ("pytest.toml", "[pytest]\n"),
        (".pytest.toml", ""),
        ("tox.ini", "[pytest]\n"),
        ("setup.cfg", "[tool:pytest]\n"),
        ("pyproject.toml", '[project]\nname="api"\n'),
    ],
)
def test_nested_pytest_discovery_is_scoped(tmp_path: Path, name: str, config: str) -> None:
    _write(tmp_path, "services/api/" + name, config)
    _write(tmp_path, "services/api/tests/test_api.py", "def test_api(): pass\n")
    _write(tmp_path, "docs/api/" + name, config)
    _write(tmp_path, "docs/api/tests/test_example.py", "def test_example(): pass\n")
    _write(tmp_path, "vendor/pytest.ini", "[pytest]\n")
    _write(tmp_path, "misc/setup.cfg", "[metadata]\n# [tool:pytest]\n")
    _write(tmp_path, "misc/tests/test.js", "")
    assert [s.step_id for s in repo_model.build_repo_model(tmp_path).test_suites] == [
        "tests:python:services/api",
    ]


@pytest.mark.parametrize(
    "body,reason",
    [
        ("", "collected no tests"),
        ("import pytest\ndef test_count(): pytest.skip('disabled')\n", "skipped every test"),
    ],
)
def test_workspace_that_ran_nothing_cannot_inherit_a_root_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    reason: str,
) -> None:
    _write(tmp_path, "pytest.ini", "[pytest]\ntestpaths = tests\n")
    _write(tmp_path, "tests/test_count.py", "def test_count(): pass\n")
    _write(tmp_path, "services/api/pyproject.toml", "[tool.pytest.ini_options]\n")
    _write(tmp_path, "services/api/test_count.py", body)
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NOT_RUN", "NOT_RUN")
    assert reason in json.dumps(fast["steps"])
    assert reason in json.dumps(report["tool_runs"])


def test_sibling_failures_retain_unique_identities_and_outrank_missing_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for folder in ("app", "lib"):
        _write(tmp_path, folder + "/pyproject.toml", "[tool.pytest.ini_options]\n")
        _write(tmp_path, folder + "/tests/test_count.py", "def test_count(): assert 1 == 2\n")
    _write(tmp_path, "other/pytest.ini", "[pytest]\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NO_SHIP", "NO_SHIP")
    assert {step["id"] for step in fast["steps"] if step.get("environment_problem")} == {
        "tests:python:other",
    }
    assert len({item["id"] for item in report["findings"]}) == 2
    assert {item["location"]["file"] for item in report["findings"]} == {
        "app/tests/test_count.py",
        "lib/tests/test_count.py",
    }


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="needs Node and npm")
@pytest.mark.parametrize("test", ["", "require('node:test').skip('offline', () => {});\n"])
def test_a_passing_root_cannot_cover_an_empty_node_suite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    test: str,
) -> None:
    _write(tmp_path, "test_root.py", "def test_root(): pass\n")
    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test"}}')
    if test:
        _write(tmp_path, "web/ok.test.js", test)
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NOT_RUN", "NOT_RUN")
    assert fast["failed_steps"] == ["tests:javascript_typescript:web"]
    [run] = [row for row in report["tool_runs"] if row["tool"] == "tests:javascript_typescript:web"]
    assert run["status"] == "not_run" and "Node" in run["reason"]


def test_a_configured_python_root_runs_alongside_nested_workspaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "pytest.toml", '[pytest]\ntestpaths=["checks"]\n')
    _write(tmp_path, "checks/test_count.py", "def test_count(): assert 1 == 2\n")
    _write(tmp_path, "api/pyproject.toml", "[tool.pytest.ini_options]\n")
    _write(tmp_path, "api/test_count.py", "def test_count(): pass\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NO_SHIP", "NO_SHIP")
    assert {step["id"]: step["ok"] for step in fast["steps"]} == {
        "pytest": False,
        "tests:python:api": True,
    }


@pytest.mark.parametrize("prefix", ["#", "ℹ"])
@pytest.mark.parametrize(
    "passed, failed, skipped, expected",
    [
        (1, 0, 0, "SHIP"),
        (0, 0, 0, "NOT_RUN"),
        (0, 0, 1, "NOT_RUN"),
        (1, 0, 1, "REVIEW"),
        (1, 1, 0, "NO_SHIP"),
    ],
)
def test_node_report_totals_are_checked_even_if_the_script_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prefix: str,
    passed: int,
    failed: int,
    skipped: int,
    expected: str,
) -> None:
    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test || true"}}')
    counts = {
        "tests": passed + failed + skipped,
        "suites": 0,
        "pass": passed,
        "fail": failed,
        "cancelled": 0,
        "skipped": skipped,
        "todo": 0,
    }
    lines = [f"{prefix} {key} {value}" for key, value in counts.items()]
    stdout = "\n".join([*lines, f"{prefix} duration_ms 10.25", ""])
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: name)
    monkeypatch.setattr(
        gate,
        "_run",
        lambda cmd, cwd: {
            "cmd": cmd,
            "rc": 0,
            "ok": True,
            "duration_ms": 2,
            "stdout": stdout,
            "stderr": "",
        },
    )
    monkeypatch.setattr(doctor_tools, "_run", lambda *args: doctor_tools._Result(0, stdout, "", 2))
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == (expected, expected)


def test_default_root_collection_does_not_import_a_workspace_twice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "tests/test_count.py", "def test_count(): assert 2 > 1\n")
    _write(tmp_path, "api/pyproject.toml", "[tool.pytest.ini_options]\n")
    _write(tmp_path, "api/version.py", "current = 2\n")
    _write(
        tmp_path,
        "api/tests/test_count.py",
        "from version import current\ndef test_count(): assert current == 2\n",
    )
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("SHIP", "SHIP")
    assert set(fast["repo"]["test_suites"]) == {"tests:python", "tests:python:api"}
    assert {step["id"] for step in fast["steps"]} == {"pytest", "tests:python:api"}


def test_workspace_fallback_preserves_a_shared_repository_interpreter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "api/pyproject.toml", "[tool.pytest.ini_options]\n")
    _write(tmp_path, "api/test_count.py", "def test_count(): pass\n")
    from sdetkit.gates.project_env import ProjectPython

    shared = ProjectPython(str(tmp_path / ".venv/bin/python"), ".venv")
    fallback = ProjectPython("python", "VIRTUAL_ENV", frozenset({"pytest"}))

    def select(root: Path, explicit: str | None) -> ProjectPython:
        return shared if root == tmp_path or explicit == shared.executable else fallback

    monkeypatch.setattr(gate, "resolve_project_python", select)
    monkeypatch.setattr(doctor_tools, "resolve_project_python", select)
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NOT_RUN", "NOT_RUN")
    assert "pytest" in fast["steps"][0]["environment_problem"]


@pytest.mark.parametrize(
    "corruption", ["truncated", "inconsistent", "duplicate", "missing", "cancelled"]
)
def test_node_bad_or_incomplete_totals_cannot_prove_success(
    tmp_path: Path, corruption: str
) -> None:
    from sdetkit import suite_readers

    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test"}}')
    [suite] = repo_model.build_repo_model(tmp_path).test_suites
    output = (
        "# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n# duration_ms 8.5\n"
    )
    output = {
        "truncated": output.partition("# duration_ms")[0],
        "inconsistent": output.replace("# tests 1", "# tests 2"),
        "duplicate": output + output,
        "missing": "",
        "cancelled": output.replace("# tests 1", "# tests 2").replace(
            "# cancelled 0", "# cancelled 1"
        ),
    }[corruption]
    evidence = suite_readers.suite_evidence(suite, "rerun", root=tmp_path)
    evidence.read(["npm", "test"], output, "")
    assert evidence.problem is not None
    assert "Node" in evidence.problem.reason


def test_workspace_symlink_after_discovery_never_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "repo"
    _write(root, "api/pytest.ini", "")
    [suite] = repo_model.build_repo_model(root).test_suites
    (root / "api").rename(tmp_path / "outside")
    try:
        (root / "api").symlink_to(tmp_path / "outside", target_is_directory=True)
    except OSError:
        pytest.skip("needs symbolic links")
    monkeypatch.setattr(doctor_tools, "_run", lambda *args: pytest.fail("ran redirected tests"))
    run, findings = doctor_tools.run_workspace_pytest(root, suite)
    assert run.status == "not_run" and not findings


def test_partial_workspace_skips_are_reviewed_even_with_another_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "api/pytest.ini", "")
    _write(
        tmp_path,
        "api/test_count.py",
        "import pytest\ndef test_count(): pass\ndef test_unavailable(): pytest.skip('offline')\n",
    )
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("REVIEW", "REVIEW")
    assert "1 skipped" in fast["steps"][0]["review_evidence"]
    assert "1 skipped" in json.dumps(report["findings"])


def test_quick_records_the_workspace_and_leaves_it_unexecuted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "api/pytest.ini", "")
    _write(tmp_path, "api/test_count.py", "def test_count(): assert False\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    monkeypatch.setattr(
        doctor_tools, "_run", lambda *args: pytest.fail("ran tests despite --quick")
    )
    doctor.main(["--no-workspace", "--quick", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    [run] = [row for row in report["tool_runs"] if row["tool"] == "tests:python:api"]
    assert run["status"] == "not_run" and "--quick" in run["reason"]
    assert report["verdict"]["decision"] == "NOT_RUN"


def test_flake_hunter_uses_the_same_root_selection_and_preserves_explicit_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sdetkit import flake_hunter
    from sdetkit.gates import gate_config

    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    _write(tmp_path, "test_count.py", "def test_count(): pass\n")
    _write(tmp_path, "api/pytest.ini", "")
    _write(tmp_path, "api/test_count.py", "def test_count(): assert False\n")
    report = flake_hunter.hunt_flakes(tmp_path, runs=2, workspace_only=True)
    assert report["verdict"] == "deterministic", report["reasons"]
    assert [run["selected"] for run in report["runs"]] == [1, 1]
    model = repo_model.build_repo_model(tmp_path)
    config = gate_config.GateConfig(pytest_args=("api",))
    assert gate_config.plan_pytest(tmp_path, config, None, False, model=model).args == ("api",)
    assert gate_config.plan_pytest(
        tmp_path, config, "api/test_count.py", False, model=model
    ).args == ("api/test_count.py",)


def test_a_skipped_python_root_cannot_inherit_a_workspace_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(
        tmp_path,
        "tests/test_root.py",
        "import pytest\ndef test_unavailable(): pytest.skip('offline')\n",
    )
    _write(tmp_path, "api/pytest.ini", "")
    _write(tmp_path, "api/test_count.py", "def test_count(): pass\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NOT_RUN", "NOT_RUN")
    assert fast["failed_steps"] == ["pytest"]
    assert "skipped every test" in fast["steps"][0]["environment_problem"]


def test_flake_hunter_requires_explicit_workspace_scoping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sdetkit import flake_hunter

    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    _write(tmp_path, "test_root.py", "def test_root(): pass\n")
    _write(tmp_path, "api/pytest.ini", "")
    _write(tmp_path, "api/test_count.py", "def test_count(): assert False\n")
    ordinary = flake_hunter.hunt_flakes(tmp_path, runs=2)
    assert ordinary["verdict"] == "broken", ordinary
    destination = tmp_path.parent / f"{tmp_path.name}.scoped.json"
    rc = flake_hunter.main(
        ["--repo-root", str(tmp_path), "--workspace-only", "--runs", "2", "--out", str(destination)]
    )
    assert rc == 0
    scoped = json.loads(destination.read_text(encoding="utf-8"))
    assert scoped["verdict"] == "deterministic"
    assert scoped["target"] == "workspace"
    assert [r["selected"] for r in scoped["runs"]] == [1, 1]


def test_only_pytest_executes_each_nested_python_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "api/pytest.ini", "")
    _write(tmp_path, "api/test_count.py", "def test_count(): assert False\n")
    _write(tmp_path, "lib/pytest.ini", "")
    _write(tmp_path, "lib/test_count.py", "def test_count(): pass\n")
    _write(tmp_path, "other/package.json", '{"scripts":{"test":"node --test"}}')
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    assert gate.main(["fast", "--only", "pytest", "--format", "json"]) == 2
    fast = json.loads(capsys.readouterr().out)
    assert fast["failed_steps"] == ["tests:python:api"]
    assert {step["id"] for step in fast["steps"]} == {"tests:python:api", "tests:python:lib"}


@pytest.mark.parametrize("prefix", ["# fail 1\n", "# pass 7\n"])
def test_node_console_messages_do_not_change_the_reported_result(
    tmp_path: Path, prefix: str
) -> None:
    from sdetkit import suite_readers

    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test"}}')
    [suite] = repo_model.build_repo_model(tmp_path).test_suites
    output = (
        prefix
        + "# Subtest: ok\nok 1 - ok\n1..1\n# tests 1\n# suites 0\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n# duration_ms 8.5\n"
    )
    evidence = suite_readers.suite_evidence(suite, "rerun", root=tmp_path)
    assert evidence.read(["npm", "test"], output, "")
    assert evidence.problem is None and evidence.finding is None


@pytest.mark.parametrize(
    ("folder", "test", "identity"),
    [
        ("", "tests/unit/parser/test_count.py", "tests:python"),
        ("api/", "test/integration/count_test.py", "tests:python:api"),
    ],
)
def test_nested_test_directories_join_the_mixed_order_inventory(
    tmp_path: Path, folder: str, test: str, identity: str
) -> None:
    _write(tmp_path, "web/package.json", '{"scripts":{"test":"node --test"}}')
    if folder:
        _write(tmp_path, folder + "pyproject.toml", '[project]\nname="api"\n')
    _write(tmp_path, folder + test, "def test_count(): assert 1 == 2\n")
    model = repo_model.build_repo_model(tmp_path)
    assert {s.step_id for s in model.test_suites} == {identity, "tests:javascript_typescript:web"}


def test_nested_fixture_does_not_make_its_parent_a_second_pytest_project(tmp_path: Path) -> None:
    _write(tmp_path, "api/pyproject.toml", '[project]\nname="api"\n')
    _write(tmp_path, "api/tests/client/requirements.txt", "")
    _write(tmp_path, "api/tests/client/test_rpc.py", "def test_rpc(): pass\n")
    _write(tmp_path, "api/examples/tests/unit/test_demo.py", "def test_demo(): pass\n")
    suites = repo_model.build_repo_model(tmp_path).test_suites
    assert [s.step_id for s in suites] == ["tests:python:api/tests/client"]


def test_passing_sibling_cannot_mask_a_deep_python_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "other/pytest.ini", "")
    _write(tmp_path, "other/test_other.py", "def test_other(): pass\n")
    _write(tmp_path, "api/pyproject.toml", '[project]\nname="api"\n')
    _write(tmp_path, "api/tests/unit/test_count.py", "def test_count(): assert 1 == 2\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NO_SHIP", "NO_SHIP")
    assert fast["failed_steps"] == ["tests:python:api"]
    assert report["findings"][0]["location"]["file"] == "api/tests/unit/test_count.py"


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="needs Node and npm")
def test_zero_exit_environment_prefixed_node_suite_cannot_hide_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "test_root.py", "def test_count(): assert 1 + 1 == 2\n")
    _write(tmp_path, "web/package.json", '{"scripts":{"test":"NODE_ENV=test node --test || true"}}')
    _write(
        tmp_path, "web/t.test.js", "require('node:test')('bad', () => { throw Error('bad') });\n"
    )
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NO_SHIP", "NO_SHIP")
    assert fast["failed_steps"] == ["tests:javascript_typescript:web"]


def test_root_conventional_pytest_and_node_share_a_directory(tmp_path: Path) -> None:
    _write(tmp_path, "package.json", '{"scripts":{"test":"node --test"}}')
    _write(tmp_path, "tests/unit/test_root.py", "def test_count(): assert 1 + 1 == 2\n")
    assert {s.step_id for s in repo_model.build_repo_model(tmp_path).test_suites} == {
        "tests:python",
        "tests:javascript_typescript",
    }


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="needs Node and npm")
def test_co_located_node_pass_cannot_cover_skipped_python_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        "tests/unit/test_one.py",
        "import pytest\ndef test_one(): pytest.skip('offline')\n",
    )
    _write(tmp_path, "package.json", '{"scripts":{"test":"node --test"}}')
    _write(tmp_path, "ok.test.js", "require('node:test')('ok', () => {});\n")
    fast, report = _reports(tmp_path, monkeypatch, capsys)
    assert (fast["verdict"]["decision"], report["verdict"]["decision"]) == ("NOT_RUN", "NOT_RUN")
