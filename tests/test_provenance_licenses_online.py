"""Dependency licenses from deps.dev, with `experimental provenance --online`.

go.mod, Cargo.lock and pom.xml hold no licenses, so offline those dependencies' licenses are
unknown. Online, each still-unknown one is looked up on deps.dev, and a copyleft license is the
`LICENSE_RISK` finding Python and npm packages already get. Offline no request is made.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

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
                system = url.split("/systems/")[1].split("/")[0]
                return {
                    "licenses": names,
                    "versionKey": {
                        "system": system.upper(),
                        "name": unquote(name),
                        "version": unquote(url.split("/versions/")[1]),
                    },
                }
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


def test_rechecking_an_online_license_finding_repeats_the_lookup(tmp_path, monkeypatch, capsys):
    import shlex

    from sdetkit import lanes
    from sdetkit.front_door import dependencies
    from sdetkit.repo_model import build_repo_model

    root = _project(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    fake = FakeDepsDev({"github.com%2Fethereum%2Fgo-ethereum": ["GPL-3.0"], "rug": ["LGPL-3.0+"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)

    def run_report(ctx, args, *, name):
        assert args == ["experimental", "provenance", "--online"]
        rc = lockfiles.main([*args[2:], "--format", "json"])
        return {"rc": rc}, args, json.loads(capsys.readouterr().out)

    monkeypatch.setattr(dependencies.common, "run_report", run_report)
    ctx = lanes.LaneContext(root=root, evidence_dir=root / "evidence", online_licenses=True)
    result = dependencies.run(build_repo_model(root), ctx)
    assert result["status"] == "failed"
    assert "golang.org/x/text" in result["not_run_reason"]
    findings = result["findings"]
    assert {f["location"]["file"] for f in findings} == {"go.mod", "Cargo.lock"}
    for finding in findings:
        command = shlex.split(finding["verify"])
        assert command[:5] == ["python", "-m", "sdetkit", "experimental", "provenance"]
        fake.urls.clear()
        assert lockfiles.main(command[5:]) == 1
        assert fake.urls
        capsys.readouterr()
    fake.fail = True
    assert lockfiles.main(command[5:]) == 2
    assert "lookup failed" in capsys.readouterr().err
    fake.fail = False
    fake.known = {}
    assert lockfiles.main(command[5:]) == 2
    assert "NOT_RUN" in capsys.readouterr().out
    missing = dependencies.run(build_repo_model(root), ctx)
    assert missing["status"] == "not_run"
    assert "rug" in missing["not_run_reason"] and "--online" in missing["setup_command"]
    fake.known = {
        "github.com%2Fethereum%2Fgo-ethereum": ["MIT"],
        "rug": ["MIT"],
        "golang.org%2Fx%2Ftext": ["MIT"],
    }
    assert lockfiles.main(command[5:]) == 0
    assert audit_provenance(root, online=True)["unverified_licenses"] == []


@pytest.mark.parametrize("online", [False, True])
def test_local_license_evidence_keeps_an_offline_recheck(tmp_path, monkeypatch, online):
    from sdetkit.front_door import dependencies

    (tmp_path / "requirements.txt").write_text("PyQt5==5.15.10\n", encoding="utf-8")
    fake = FakeDepsDev({}, fail=True)
    monkeypatch.setattr(depsdev, "_fetch", fake)
    report = audit_provenance(tmp_path, online=online)
    [item] = report["violations"]
    assert item["category"] == "LICENSE_RISK"
    assert (
        dependencies._finding(tmp_path, item)["verify"]
        == "python -m sdetkit experimental provenance"
    )
    assert not fake.urls


def test_same_name_in_another_ecosystem_keeps_its_own_license_evidence(tmp_path, monkeypatch):
    from sdetkit.front_door import dependencies

    root = _project(tmp_path)
    npm = root / "package-lock.json"
    npm.write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {"node_modules/rug": {"version": "1.0.0", "license": "GPL-3.0"}},
            }
        ),
        encoding="utf-8",
    )
    fake = FakeDepsDev({"rug": ["LGPL-3.0+"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)
    report = audit_provenance(root, online=True)
    assert _risks(report) == [("rug", "Cargo.lock"), ("rug", "package-lock.json")]
    hints = {v["file"]: dependencies._finding(root, v)["verify"] for v in report["violations"]}
    assert hints == {
        "Cargo.lock": "python -m sdetkit experimental provenance --online",
        "package-lock.json": "python -m sdetkit experimental provenance",
    }
    npm.unlink()
    assert _risks(audit_provenance(root, online=True)) == [("rug", "Cargo.lock")]
    assert _risks(audit_provenance(root, online=False)) == []


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"licenses": ["MIT"]},
        {"licenses": []},
        {"licenses": ["non-standard"]},
        {"licenses": [True]},
        {"licenses": ["LicenseRef-Unclassified"]},
        {
            "licenses": ["MIT"],
            "versionKey": {"system": "GO", "name": GPL_MODULE, "version": "v1.12.0"},
        },
        {
            "licenses": ["MIT"],
            "versionKey": {"system": "CARGO", "name": GPL_MODULE, "version": "v1.13.0"},
        },
        {
            "licenses": ["MIT"],
            "versionKey": {"system": "GO", "name": "other", "version": "v1.13.0"},
        },
    ],
)
def test_missing_or_unusable_lookup_is_not_license_clearance(tmp_path, monkeypatch, capsys, answer):
    (tmp_path / "go.mod").write_text(f"module example.com/demo\nrequire {GPL_MODULE} v1.13.0\n")
    if answer and answer.get("licenses") != ["MIT"]:
        answer["versionKey"] = {"system": "GO", "name": GPL_MODULE, "version": "v1.13.0"}
    monkeypatch.setattr(depsdev, "_fetch", lambda url: answer)
    assert lockfiles.main([str(tmp_path), "--online", "--format", "json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "NOT_RUN"
    assert report["unverified_licenses"] == [
        {"file": "go.mod", "ecosystem": "go", "name": GPL_MODULE, "version": "v1.13.0"}
    ]
    assert GPL_MODULE in lockfiles.render_provenance_markdown(report)


def test_partial_lookup_retains_known_blockers_and_the_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(depsdev, "_fetch", FakeDepsDev({"rug": ["LGPL-3.0+", "non-standard"]}))
    report = audit_provenance(_project(tmp_path), online=True)
    assert report["verdict"] == "FAIL" and _risks(report) == [("rug", "Cargo.lock")]
    assert {item["name"] for item in report["unverified_licenses"]} == {
        GPL_MODULE,
        "golang.org/x/text",
    }


def test_a_capped_lookup_cannot_clear_a_review(tmp_path, monkeypatch):
    monkeypatch.setattr(depsdev, "MAX_LOOKUPS", 1)
    fake = FakeDepsDev({"github.com%2Fethereum%2Fgo-ethereum": ["MIT"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)
    report = audit_provenance(_project(tmp_path), online=True)
    assert len(fake.urls) == 1
    assert report["verdict"] == "NOT_RUN"
    assert {p["name"] for p in report["unverified_licenses"]} == {"rug", "golang.org/x/text"}


def test_a_later_service_failure_keeps_the_first_confirmed_risk(tmp_path, monkeypatch):
    fake = FakeDepsDev({"github.com%2Fethereum%2Fgo-ethereum": ["GPL-3.0"]})

    def partial(url):
        answer = fake(url)
        fake.fail = True
        return answer

    monkeypatch.setattr(depsdev, "_fetch", partial)
    report = audit_provenance(_project(tmp_path), online=True)
    assert report["verdict"] == "FAIL"
    assert _risks(report) == [(GPL_MODULE, "go.mod")]
    assert {item["name"] for item in report["unverified_licenses"]} == {"golang.org/x/text", "rug"}


def test_a_python_license_cannot_clear_a_crate_of_the_same_name(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("requests==2.32.3\n")
    (tmp_path / "Cargo.lock").write_text(
        'version = 3\n[[package]]\nname = "requests"\nversion = "0.0.30"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
    )
    fake = FakeDepsDev({"requests": ["GPL-3.0"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)
    assert _risks(audit_provenance(tmp_path, online=True)) == [("requests", "Cargo.lock")]
    assert fake.urls == [depsdev.version_url("rust", "requests", "0.0.30")]
    fake.known.clear()
    assert audit_provenance(tmp_path, online=True)["verdict"] == "NOT_RUN"


@pytest.mark.parametrize(
    ("versions", "verdict"),
    [(["1.0"], "PASS"), ([], "NOT_RUN"), (["1.0", "2.0"], "NOT_RUN")],
)
def test_maven_lookup_needs_one_matching_managed_version(tmp_path, monkeypatch, versions, verdict):
    package = "<groupId>g</groupId><artifactId>a</artifactId>"
    managed = "".join(f"<dependency>{package}<version>{v}</version></dependency>" for v in versions)
    (tmp_path / "pom.xml").write_text(
        f"<project><dependencyManagement><dependencies>{managed}</dependencies></dependencyManagement>"
        f"<dependencies><dependency>{package}</dependency></dependencies></project>"
    )
    fake = FakeDepsDev({"g%3Aa": ["MIT"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)
    report = audit_provenance(tmp_path, online=True)
    assert report["verdict"] == verdict
    assert len(fake.urls) == len(versions)
    if verdict == "PASS":
        assert report["unverified_licenses"] == []


@pytest.mark.parametrize("online", [False, True])
@pytest.mark.parametrize("other", ["react_dom", "react.dom", "react--dom"])
def test_npm_license_evidence_needs_the_exact_name(tmp_path, monkeypatch, other, online):
    packages = {
        "node_modules/react-dom": {"version": "1.0.0"},
        f"node_modules/{other}": {"version": "1.0.0"},
    }
    (tmp_path / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8"
    )
    fake = FakeDepsDev({other: ["GPL-3.0"]})
    monkeypatch.setattr(depsdev, "_fetch", fake)

    report = audit_provenance(tmp_path, online=online)
    if not online:
        assert report["license_summary"]["permissive"] == 1
        assert report["license_summary"]["unknown"] == 1
        assert not fake.urls
        return

    assert report["verdict"] == "FAIL"
    assert _risks(report) == [(other, "package-lock.json")]
    assert fake.urls == [depsdev.version_url("javascript", other, "1.0.0")]
    fake.known.clear()
    missing = audit_provenance(tmp_path, online=True)
    assert missing["verdict"] == "NOT_RUN"
    assert [p["name"] for p in missing["unverified_licenses"]] == [other]
    fake.known[other] = ["MIT"]
    assert audit_provenance(tmp_path, online=True)["verdict"] == "PASS"


def test_first_lookup_outage_keeps_local_blocker_and_identifies_gap(tmp_path, monkeypatch, capsys):
    (tmp_path / "requirements.txt").write_text("PyQt5==5.15.10\n", encoding="utf-8")
    (tmp_path / "go.mod").write_text(
        f"module example.com/demo\nrequire {GPL_MODULE} v1.13.0\n", encoding="utf-8"
    )
    fake = FakeDepsDev({}, fail=True)
    monkeypatch.setattr(depsdev, "_fetch", fake)
    rc = lockfiles.main(["provenance", str(tmp_path), "--online", "--format", "json"])
    assert rc == 1
    assert fake.urls == [depsdev.version_url("go", GPL_MODULE, "v1.13.0")]
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["verdict"] == "FAIL"
    assert _risks(report) == [("pyqt5", "requirements.txt")]
    assert [p["name"] for p in report["unverified_licenses"]] == [GPL_MODULE]
    assert "online license lookup failed" in output.err
    assert GPL_MODULE in lockfiles.render_provenance_markdown(report)


def test_first_outage_writes_blocker_to_the_dependency_lane_report(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    (root / "requirements.txt").write_text("PyQt5==5.15.10\n", encoding="utf-8")
    monkeypatch.setattr(depsdev, "_fetch", FakeDepsDev({}, fail=True))
    out = root / "provenance.json"
    args = [str(root), "--online", "--format", "json", "--out", str(out)]
    assert lockfiles.main(args) == 1
    output = capsys.readouterr()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved == json.loads(output.out)
    assert _risks(saved) == [("pyqt5", "requirements.txt")]
    assert saved["license_lookup_error"] in output.err
    assert saved["license_lookup_error"] in lockfiles.render_provenance_markdown(saved)
    assert {p["name"] for p in saved["unverified_licenses"]} == {
        GPL_MODULE,
        "golang.org/x/text",
        "rug",
    }
