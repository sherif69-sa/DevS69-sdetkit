"""Dependency licenses from deps.dev, with `experimental provenance --online`.

go.mod, Cargo.lock and pom.xml hold no licenses, so offline those dependencies' licenses are
unknown. Online, each still-unknown one is looked up on deps.dev, and a copyleft license is the
`LICENSE_RISK` finding Python and npm packages already get. Offline no request is made.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import depsdev, lockfiles
from sdetkit.lockfiles import audit_provenance

GPL_MODULE = "github.com/ethereum/go-ethereum"


class FakeDepsDev:
    def __init__(self, known: dict[str, list[str]], *, fail: bool = False) -> None:
        self.known, self.fail, self.urls = known, fail, []

    def __call__(self, url: str) -> Any:
        self.urls.append(url)
        if self.fail:
            raise depsdev.DepsDevError("could not reach deps.dev (https://api.deps.dev): timed out")
        for name, names in self.known.items():
            if f"/packages/{name}/" in url:
                return {"licenses": names}
        return None  # not known (404)


def _project(root: Path) -> Path:
    (root / "go.mod").write_text(f"module example.com/app\n\ngo 1.21\n\nrequire (\n\t{GPL_MODULE} v1.13.0\n"
                                 "\tgolang.org/x/text v0.14.0\n)\n", encoding="utf-8")  # fmt: skip
    (root / "Cargo.lock").write_text('version = 3\n\n[[package]]\nname = "rug"\nversion = "1.22.0"\n'
                                     'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
                                     encoding="utf-8")  # fmt: skip
    (root / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
        "": {"name": "app"}, "node_modules/left-pad": {"version": "1.3.0", "license": "WTFPL"}}}),
        encoding="utf-8")  # fmt: skip
    return root


def _risks(report: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted(
        (v["package"], v["file"]) for v in report["violations"] if v["category"] == "LICENSE_RISK"
    )


def test_online_a_copyleft_license_the_lockfile_does_not_hold_is_a_risk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDepsDev({"github.com%2Fethereum%2Fgo-ethereum": ["GPL-3.0", "MIT"], "rug": ["LGPL-3.0+"],
                        "golang.org%2Fx%2Ftext": ["BSD-3-Clause"]})  # fmt: skip
    monkeypatch.setattr(depsdev, "_fetch", fake)

    report = audit_provenance(_project(tmp_path), online=True)

    assert _risks(report) == [(GPL_MODULE, "go.mod"), ("rug", "Cargo.lock")]
    message = next(v["message"] for v in report["violations"] if v["package"] == "rug")
    assert "LGPL-3.0+ (deps.dev)" in message
    # left-pad's license is in the lockfile: not looked up.
    assert not any("left-pad" in url for url in fake.urls)
    assert any(
        "/systems/go/packages/github.com%2Fethereum%2Fgo-ethereum/versions/v1.13.0" in url
        for url in fake.urls
    )


def test_offline_no_request_is_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDepsDev({})
    monkeypatch.setattr(depsdev, "_fetch", fake)

    report = audit_provenance(_project(tmp_path))

    assert fake.urls == [] and _risks(report) == []


def test_allow_copyleft_reports_no_risk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(depsdev, "_fetch", FakeDepsDev({"rug": ["LGPL-3.0+"]}))

    assert _risks(audit_provenance(_project(tmp_path), policy="allow-copyleft", online=True)) == []


def test_when_deps_dev_cannot_be_reached_the_audit_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(depsdev, "_fetch", FakeDepsDev({}, fail=True))

    rc = lockfiles.main(["provenance", str(_project(tmp_path)), "--online", "--format", "json"])

    assert rc == 2
    assert "online license lookup failed: could not reach deps.dev" in capsys.readouterr().err


def test_attack_online_runs_the_audit_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit import lanes
    from sdetkit.front_door import dependencies

    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lanes, "LANES", {dependencies.LANE_ID: dependencies.LANE})
    commands: list[list[str]] = []
    monkeypatch.setattr(dependencies.common, "run_report",
                        lambda ctx, args, name: (commands.append(list(args)), (None, [], None))[1])  # fmt: skip
    root = _project(tmp_path / "p") if (tmp_path / "p").mkdir() is None else tmp_path

    lanes.run_lanes(root)
    monkeypatch.setenv("SDETKIT_ONLINE", "1")
    lanes.run_lanes(root)

    assert commands == [dependencies.AUDIT, [*dependencies.AUDIT, "--online"]]


@pytest.mark.network
def test_the_real_deps_dev_knows_go_ethereums_license() -> None:
    found = depsdev.licenses([("go", GPL_MODULE, "v1.13.0")])

    assert "GPL-3.0" in found[("go", GPL_MODULE, "v1.13.0")]
