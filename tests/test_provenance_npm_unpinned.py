"""npm dependencies that are not pinned: a range in package.json with no lockfile to pin it.

With a lockfile (npm, yarn, pnpm or bun), `^1.3.0` is fine: the lockfile records the exact
version every install gets. Without one, every install may get other code, the risk an unpinned
requirements.txt line has, so each such dependency is `provenance.UNPINNED`. Exact versions and
local packages (`file:`, `workspace:`) are pinned.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import dependencies
from sdetkit.lockfiles import audit_provenance


def _package(root: Path, **sections: dict[str, str]) -> None:
    (root / "package.json").write_text(json.dumps({"name": "app", **sections}), encoding="utf-8")


def _unpinned(root: Path) -> list[str]:
    return sorted(
        v["package"] for v in audit_provenance(root)["violations"] if v["category"] == "UNPINNED"
    )


def test_ranges_without_a_lockfile_are_unpinned(tmp_path: Path) -> None:
    _package(tmp_path,
             dependencies={"caret": "^1.3.0", "tilde": "~2.0.1", "star": "*", "latest": "latest",
                           "branch": "github:user/repo#main", "exact": "4.17.21", "local": "file:../lib"},
             devDependencies={"dev-range": ">=5", "dev-exact": "=5.0.0"})  # fmt: skip

    assert _unpinned(tmp_path) == ["branch", "caret", "dev-range", "latest", "star", "tilde"]


@pytest.mark.parametrize(
    "lockfile", ["package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock"]
)
def test_a_lockfile_pins_the_ranges(tmp_path: Path, lockfile: str) -> None:
    _package(tmp_path, dependencies={"caret": "^1.3.0"})
    (tmp_path / lockfile).write_text("{}" if lockfile.endswith(".json") else "", encoding="utf-8")

    assert _unpinned(tmp_path) == []


def test_the_dependencies_lane_applies_to_package_json_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {dependencies.LANE_ID: dependencies.LANE})
    root = tmp_path / "web"
    root.mkdir()
    _package(root, dependencies={"left-pad": "^1.3.0"})

    [record] = lane.run_lanes(root).records

    assert record["status"] in ("review", "failed")
    assert [f["rule_id"] for f in record["findings"]] == ["provenance.UNPINNED"]
    assert "lockfile" in record["findings"][0]["fix"]
