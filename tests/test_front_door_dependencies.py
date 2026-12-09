"""The `dependencies` lane: the lockfile audit (`sdetkit experimental provenance`) as a lane.

PRODUCT_PLAN.md 2.2, row 6. It reads the audit's violations: a look-alike package name or a
disallowed license is a blocker, an unpinned requirement major, each at the line of the file
that names the package. A project with no lockfile or requirements file it can read has nothing
for this lane: it does not apply.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import dependencies
from sdetkit.repo_model import build_repo_model


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(dependencies.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_dependencies() -> None:
    assert lane.LANES["dependencies"] is dependencies.LANE


def test_it_applies_only_where_a_lockfile_or_requirements_file_is(tmp_path: Path) -> None:
    with_reqs = _project(tmp_path / "a", {"requirements.txt": "requests==2.32.3\n"})
    without = _project(tmp_path / "b", {"app.py": "x = 1\n"})

    assert dependencies.LANE.applies(build_repo_model(with_reqs)) is True
    assert dependencies.LANE.applies(build_repo_model(without)) is False


def test_pinned_ordinary_requirements_read_passed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "requests==2.32.3\nidna==3.10\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED, record["findings"]


def test_a_look_alike_package_name_is_a_blocker_at_its_line(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "idna==3.10\nreqeusts==2.0.0\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    finding = next(f for f in record["findings"] if f["rule_id"] == "provenance.SUSPICIOUS_NAME")
    assert finding["severity"] == "blocker"
    assert finding["location"] == {"file": "requirements.txt", "line": 2}
    assert "reqeusts" in finding["message"]


def test_an_unpinned_requirement_is_major(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "requests>=2\n"})

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if f["rule_id"] == "provenance.UNPINNED")
    assert finding["severity"] == "major"
    assert finding["location"] == {"file": "requirements.txt", "line": 1}
    assert "==" in finding["fix"]
    assert record["status"] == lane.LANE_REVIEW


def test_an_audit_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "requests==2.32.3\n"})
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []
