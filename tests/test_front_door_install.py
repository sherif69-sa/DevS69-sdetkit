"""The `install` lane: `pip install .` into a new virtual environment (PRODUCT_PLAN.md 2.2, 3.8).

From outside the checkout it imports every top-level module the installed distribution holds
and runs every console script with `--help`. Each failure is a blocker; no package index is
`not_run`; an npm package goes to the npm half (test_front_door_install_npm.py); a project
with no packaging metadata does not apply.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import install
from tests.planted_matrix import _PACKAGED, _PYPROJECT, _SOURCE, build


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {install.LANE_ID: install.LANE})
    return build(tmp_path / "project", None)


def _package(
    root: Path, *, dependencies: str = "[]", source: str = _SOURCE, extra: str = ""
) -> None:
    packaged = _PACKAGED.replace("dependencies = []", f"dependencies = {dependencies}")
    (root / "pyproject.toml").write_text(packaged + extra + _PYPROJECT, encoding="utf-8")
    (root / "src" / "planted" / "__init__.py").write_text(source, encoding="utf-8")


def _record(root: Path) -> dict[str, Any]:
    result = lane.run_lanes(root)
    assert result.records, result.not_applicable
    return dict(result.records[0])


def _rules(record: dict[str, Any]) -> list[str]:
    return [finding["rule_id"] for finding in record["findings"]]


def test_a_package_that_installs_and_imports_passes(project: Path) -> None:
    _package(project, dependencies='["idna"]', source="import idna  # noqa: F401\n\n" + _SOURCE)

    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])
    names = [Path(run["stdout"]).name for run in record["tool_runs"]]
    assert "import-planted.stdout.txt" in names


def test_an_undeclared_dependency_fails_the_import(project: Path) -> None:
    _package(project, source="import idna  # noqa: F401\n\n" + _SOURCE)

    record = _record(project)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.import_fails"]
    [finding] = record["findings"]
    assert finding["severity"] == "blocker"
    assert "`import planted` fails" in finding["message"]
    assert "No module named 'idna'" in finding["evidence"]


def test_a_console_script_naming_a_missing_function_fails(project: Path) -> None:
    _package(project, extra='[project.scripts]\nplanted = "planted:main"\n\n')

    record = _record(project)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.script_fails"]
    assert "main" in record["findings"][0]["evidence"]


def test_a_build_that_fails_is_a_blocker(project: Path) -> None:
    _package(project)
    text = (project / "pyproject.toml").read_text(encoding="utf-8")
    (project / "pyproject.toml").write_text(
        text.replace('version = "0.1.0"', 'version = "not a version"'), encoding="utf-8"
    )

    record = _record(project)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.install_fails"]


def test_without_the_package_index_it_is_not_tested(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _package(project)
    # Port 9 (discard) is closed: pip cannot fetch the build backend.
    monkeypatch.setenv("PIP_INDEX_URL", "http://127.0.0.1:9/simple")
    monkeypatch.setenv("PIP_RETRIES", "0")
    monkeypatch.setenv("PIP_TIMEOUT", "2")

    record = _record(project)

    assert record["status"] == "not_run"
    assert "could not reach the package index" in record["not_run_reason"]


def test_an_npm_package_goes_to_the_npm_half(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # tests/test_front_door_install_npm.py runs the npm half itself; without npm it says so.
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {install.LANE_ID: install.LANE})
    monkeypatch.setattr(lane, "find_tool", lambda name: None)
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text(json.dumps({"name": "web", "version": "1.0.0"}), "utf-8")
    (root / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

    record = _record(root)

    assert record["status"] == "not_run"
    assert record["not_run_reason"].startswith("npm is not installed")


def test_a_project_without_packaging_metadata_does_not_apply(project: Path) -> None:
    assert lane.run_lanes(project).not_applicable == ["install"]


def test_a_dependency_that_does_not_exist_is_a_blocker_not_an_outage(project: Path) -> None:
    # pip says "from versions: none" for both; the index answering for pip tells them apart.
    _package(project, dependencies='["sdetkit-no-such-package-zz9"]')

    record = _record(project)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.install_fails"]
