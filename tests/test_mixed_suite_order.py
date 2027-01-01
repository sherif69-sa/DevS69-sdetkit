"""A stable suite must not vouch for a sibling's test order."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes
from sdetkit.front_door import flakiness, shuffled
from sdetkit.repo_model import TestSuite as Suite
from sdetkit.repo_model import build_repo_model


def _lane(root: Path, profile: str = "default") -> dict[str, Any]:
    evidence = root.parent / "evidence"
    evidence.mkdir(exist_ok=True)
    result = flakiness.run(build_repo_model(root), lanes.LaneContext(root, evidence, profile))
    assert not lanes.validate_lane(result, project_root=root)
    return result


def _module(root: Path, folder: str) -> Path:
    path = root / folder
    path.mkdir(parents=True)
    (path / "go.mod").write_text("module example.com/count\n\ngo 1.21\n")
    (path / "count_test.go").write_text(
        'package count\nimport "testing"\n'
        'func TestCount(t *testing.T) { if Count()!=2 { t.Error("expected two") } }\n'
        'func TestStable(t *testing.T) { if Count()<1 { t.Error("expected positive") } }\n'
    )
    (path / "count.go").write_text("package count\nfunc Count() int { return 2 }\n")
    return path


def _node(root: Path) -> Path:
    web = root / "web app"
    web.mkdir(parents=True)
    (web / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    (web / "verify.test.js").write_text(
        "const test=require('node:test'), a=require('node:assert/strict');\n"
        "test('check',()=>a.equal(1,1));test('check two',()=>a.equal(2,2));\n"
    )
    return web


def test_sibling_failure_and_repair_use_all_three_runners(tmp_path: Path) -> None:
    if not shutil.which("go") or shuffled.node_cannot_shuffle():
        pytest.skip("requires Go and a Node runner with --test-random-seed")
    project = tmp_path / "app"
    web = _node(project)
    api = _module(project, "api")
    (project / "pytest.ini").write_text("[pytest]\ntestpaths=tests\n")
    (project / "tests").mkdir()
    (project / "tests/test_example.py").write_text(
        "def test_sum(): assert 2 + 3 == 5\ndef test_product(): assert 2 * 3 == 6\n"
    )
    logs = set()
    for value, status in ((1, "failed"), (2, "passed")):
        (api / "count.go").write_text(f"package count\nfunc Count() int {{ return {value} }}\n")
        result = _lane(project, "release")
        assert result["status"] == status
        runs = result["tool_runs"]
        assert {Path(run["cwd"]) for run in runs} == {web, api, project}
        current = {run["stdout"] for run in runs}
        assert len(current) == len(runs) == 1 + 2 * (1 + len(shuffled.SEEDS))
        assert all(Path(log).is_file() for log in current)
        assert logs.isdisjoint(current)
        logs.update(current)
        if status == "failed":
            [finding] = result["findings"]
            assert "TestCount" in finding["evidence"]
            assert "api" in finding["message"]
            assert "cd api" in finding["verify"]


@pytest.mark.parametrize("other", ["missing", "crash", "pass"])
def test_incomplete_or_passing_sibling_cannot_clear_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    root = tmp_path / "app"
    _module(root, "one")
    _module(root, "two")
    seen = set()

    def runner(**kwargs: Any) -> dict[str, Any]:
        name = kwargs["workspace"].name
        seen.add(name)
        if name == "two" and other == "crash":
            raise OSError("could not execute go")
        if name == "two" and other == "missing":
            return {"outcomes": {}, "exit_code": 0}
        state = "failed" if name == "one" else "passed"
        return {"outcomes": {"count::TestCount": state}, "exit_code": int(state == "failed")}

    monkeypatch.setattr(lanes, "find_tool", lambda name: name)
    monkeypatch.setattr("sdetkit.go_tests.run_go_tests", runner)
    record = _lane(root)
    assert seen == {"one", "two"}
    assert record["status"] == "failed"
    [finding] = record["findings"]
    assert "cd one" in finding["location"]["command"]
    if other != "pass":
        assert "two" in record["not_run_reason"]
        assert record["setup_command"]
    else:
        assert not record["not_run_reason"]


def test_nested_only_uses_its_directory_and_quotes_the_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "app"
    web = _node(root)
    seen = []

    def runner(_name: str, **kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs["workspace"])
        return {"outcomes": {"case": "failed"}, "exit_code": 1}

    monkeypatch.setattr(shuffled, "node_cannot_shuffle", lambda: "")
    monkeypatch.setattr("sdetkit.js_tests.run_js_tests", runner)
    record = _lane(root)
    assert seen == [web] * (1 + len(shuffled.SEEDS))
    assert record["status"] == "failed"
    assert "cd 'web app'" in record["findings"][0]["verify"]


@pytest.mark.parametrize("directory", ["../outside", "missing", "link"])
def test_unsafe_or_missing_workspace_never_falls_back_to_the_root(
    tmp_path: Path, directory: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    root = tmp_path / "app"
    root.mkdir()
    if directory == "link":
        (tmp_path / "outside").mkdir()
        try:
            (root / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
        except OSError:
            pytest.skip("requires symbolic links")
    model = replace(
        build_repo_model(root), test_suites=(Suite("go", directory, ("go test ./...",)),)
    )
    monkeypatch.setattr(lanes, "find_tool", lambda name: name)
    monkeypatch.setattr(
        "sdetkit.go_tests.run_go_tests", lambda **kw: pytest.fail("ran another suite")
    )
    result = flakiness.run(model, lanes.LaneContext(root, tmp_path / "ev"))
    assert result["status"] == "not_run"
    assert directory in result["not_run_reason"]
    assert result["setup_command"]


def test_python_orders_keep_colliding_module_names_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "app"
    api = root / "services" / "api"
    for folder in (root, api):
        (folder / "tests").mkdir(parents=True)
        (folder / "tests/test_count.py").write_text(
            "def test_count(): assert 1 + 2 == 3\ndef test_more(): assert 2 + 2 == 4\n"
        )
    (api / "pytest.ini").write_text("[pytest]\n")
    monkeypatch.setattr(flakiness, "RUNS", 2)
    record = _lane(root)
    assert record["status"] == "passed", record["not_run_reason"]
    assert {r["suite"] for r in record["tool_runs"]} == {
        "tests:python",
        "tests:python:services/api",
    }
    for run in record["tool_runs"]:
        assert "--workspace-only" in run["command"]
        assert [r["selected"] for r in run["pytest"]["runs"]] == [2, 2]


def test_explicit_node_glob_is_used_in_each_order_and_replay(tmp_path: Path) -> None:
    if shuffled.node_cannot_shuffle():
        pytest.skip("requires a Node runner with --test-random-seed")
    root = tmp_path / "app"
    web = _node(root)
    (web / "package.json").write_text('{"scripts":{"test":"node --test checks/*.js"}}')
    checks = web / "checks"
    checks.mkdir()
    (checks / "required.js").write_text(
        "const test=require('node:test');test('required',()=>{throw Error('broken')});\n"
        "test('another',()=>{});\n"
    )
    result = _lane(root)
    assert result["status"] == "failed"
    [finding] = result["findings"]
    assert "required" in finding["evidence"]
    assert "checks/*.js" in finding["verify"]
    assert all("checks/*.js" in run["command"] for run in result["tool_runs"])


@pytest.mark.parametrize(
    "script", ["node --test ../other.js", "node --test && npm run extra", "node --test $CASES"]
)
def test_unresolved_node_selection_does_not_run_default_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    root = tmp_path / "app"
    web = _node(root)
    (web / "package.json").write_text(json.dumps({"scripts": {"test": script}}))
    monkeypatch.setattr(shuffled, "node_cannot_shuffle", lambda: "")
    monkeypatch.setattr(
        "sdetkit.js_tests.run_js_tests", lambda *a, **kw: pytest.fail("ran default tests")
    )
    result = _lane(root)
    assert result["status"] == "not_run"
    assert "selection" in result["not_run_reason"]
