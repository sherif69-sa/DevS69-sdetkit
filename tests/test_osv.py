"""OSV lookups behind `security scan --online` and `sdetkit attack --online`.

Every pinned dependency sdetkit reads (Python, npm, Go, Rust, Maven) is asked about in one batch
request; each known vulnerability is a `SEC_DEP_VULN` finding with its advisory id, CVE, summary
and fixed version. Without `--online` no request is made. The logic is tested against a fake
OSV; one network test asks the real one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import sdetkit.cli as cli
from sdetkit import osv
from sdetkit.gates import security_gate as sg

LODASH_ADVISORY = {
    "id": "GHSA-35jh-r3h4-6jhm",
    "aliases": ["CVE-2021-23337"],
    "summary": "Command Injection in lodash",
    "database_specific": {"severity": "HIGH"},
    "affected": [{"package": {"name": "lodash", "ecosystem": "npm"},
                  "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "4.17.21"}]}]}],
}  # fmt: skip


def _project(root: Path) -> Path:
    files = {
        "requirements.txt": "idna==3.10\nrequests>=2\n",
        "package-lock.json": json.dumps({"lockfileVersion": 3, "packages": {
            "": {"name": "app"}, "node_modules/lodash": {"version": "4.17.20"}}}),
        "go.mod": "module example.com/app\n\ngo 1.21\n\nrequire golang.org/x/text v0.3.7\n",
        "Cargo.lock": 'version = 3\n\n[[package]]\nname = "smallvec"\nversion = "1.6.0"\n'
                      'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        "pom.xml": "<project><properties><log4j.version>2.14.1</log4j.version></properties>"
                   "<dependencies><dependency><groupId>org.apache.logging.log4j</groupId>"
                   "<artifactId>log4j-core</artifactId><version>${log4j.version}</version>"
                   "</dependency><dependency><groupId>x</groupId><artifactId>ranged</artifactId>"
                   "<version>[1.0,)</version></dependency></dependencies></project>",
    }  # fmt: skip
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


class FakeOsv:
    def __init__(self, vulns: dict[str, list[str]] | None = None, *, fail: bool = False) -> None:
        self.vulns = vulns or {}
        self.fail = fail
        self.calls: list[tuple[str, Any]] = []

    def __call__(self, url: str, body: bytes | None) -> Any:
        self.calls.append((url, json.loads(body) if body else None))
        if self.fail:
            raise osv.OsvError("could not reach OSV (https://api.osv.dev): timed out")
        if body is not None:
            queries = json.loads(body)["queries"]
            return {"results": [{"vulns": [{"id": i} for i in self.vulns.get(q["package"]["name"], [])]}
                                for q in queries]}  # fmt: skip
        return (
            LODASH_ADVISORY
            if url.endswith(LODASH_ADVISORY["id"])
            else {"id": url.rsplit("/", 1)[-1]}
        )


def test_every_pinned_dependency_of_every_ecosystem_is_gathered(tmp_path: Path) -> None:
    packages = {(p.ecosystem, p.name, p.version, p.file) for p in osv.gather(_project(tmp_path))}

    assert packages == {
        ("python", "idna", "3.10", "requirements.txt"),
        ("javascript", "lodash", "4.17.20", "package-lock.json"),
        ("go", "golang.org/x/text", "v0.3.7", "go.mod"),
        ("rust", "smallvec", "1.6.0", "Cargo.lock"),
        # The ${property} is resolved; the [1.0,) range moves, so it is not asked about.
        ("java", "org.apache.logging.log4j:log4j-core", "2.14.1", "pom.xml"),
    }


def test_one_batch_query_names_each_package_in_its_ecosystem(tmp_path: Path) -> None:
    fake = FakeOsv()

    assert osv.known_vulnerabilities(_project(tmp_path), fetch=fake) == []

    [(url, body)] = fake.calls
    assert url == osv.QUERY_URL
    assert sorted(q["package"]["ecosystem"] for q in body["queries"]) == [
        "Go", "Maven", "PyPI", "crates.io", "npm"]  # fmt: skip


def test_a_known_vulnerability_carries_its_cve_summary_severity_and_fix(tmp_path: Path) -> None:
    fake = FakeOsv({"lodash": [LODASH_ADVISORY["id"]]})

    [(package, advisory)] = osv.known_vulnerabilities(_project(tmp_path), fetch=fake)

    assert (package.name, package.version, package.file) == (
        "lodash",
        "4.17.20",
        "package-lock.json",
    )
    assert advisory.aliases == ["CVE-2021-23337"] and advisory.fixed == ["4.17.21"]
    assert osv.severity(advisory) == "error"
    assert osv.describe(package, advisory) == (
        "lodash==4.17.20 has a known vulnerability (GHSA-35jh-r3h4-6jhm, CVE-2021-23337): "
        "Command Injection in lodash; fixed in 4.17.21"
    )


def test_a_project_with_nothing_pinned_makes_no_request(tmp_path: Path) -> None:
    fake = FakeOsv()
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    assert osv.known_vulnerabilities(tmp_path, fetch=fake) == []
    assert fake.calls == []


@pytest.mark.parametrize(
    ("rated", "severity"),
    [
        ("CRITICAL", "error"),
        ("HIGH", "error"),
        ("", "error"),
        ("MODERATE", "warn"),
        ("LOW", "info"),
    ],
)
def test_severity_follows_the_advisory(rated: str, severity: str) -> None:
    assert osv.severity(osv.Advisory(id="X", severity=rated)) == severity


def test_security_scan_online_reports_the_vulnerability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(osv, "_fetch", FakeOsv({"lodash": [LODASH_ADVISORY["id"]]}))
    root = _project(tmp_path)

    cli.main(["security", "scan", "--root", str(root), "--online", "--format", "json",
              "--fail-on", "none"])  # fmt: skip

    findings = [
        f for f in json.loads(capsys.readouterr().out)["findings"] if f["rule_id"] == "SEC_DEP_VULN"
    ]
    assert [(f["path"], f["line"], f["severity"]) for f in findings] == [
        ("package-lock.json", 1, "error")
    ]
    assert "CVE-2021-23337" in findings[0]["message"]
    assert findings[0]["suggestion"] == "Upgrade lodash to 4.17.21."


def test_without_online_no_request_is_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOsv()
    monkeypatch.setattr(osv, "_fetch", fake)

    findings, _ = sg.run_security_scan(_project(tmp_path), allowlist_path=tmp_path / "none.json",
                                       online=False, sbom_output=None)  # fmt: skip

    assert fake.calls == []
    assert not [f for f in findings if f.rule_id == "SEC_DEP_VULN"]


def test_when_osv_cannot_be_reached_the_online_scan_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(osv, "_fetch", FakeOsv(fail=True))

    with pytest.raises(
        sg.SecurityScanError, match="online dependency scan failed: could not reach OSV"
    ):
        sg.run_security_scan(_project(tmp_path), allowlist_path=tmp_path / "none.json",
                             online=True, sbom_output=None)  # fmt: skip


def test_attack_online_runs_the_code_security_scan_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit import lanes
    from sdetkit.front_door import attack, code_security

    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv(code_security.ONLINE_ENV, raising=False)
    monkeypatch.setattr(lanes, "LANES", {code_security.LANE_ID: code_security.LANE})
    monkeypatch.setattr(attack, "_register_builtin_lanes", lambda: None)
    commands: list[list[str]] = []
    monkeypatch.setattr(code_security.common, "run_report",
                        lambda ctx, args, name: (commands.append(list(args)), (None, [], None))[1])  # fmt: skip
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    attack.main(["--root", str(tmp_path), "--format", "json", "--out", str(tmp_path / "a.json")])
    attack.main(
        ["--root", str(tmp_path), "--online", "--format", "json", "--out", str(tmp_path / "b.json")]
    )

    assert commands == [code_security.SCAN, [*code_security.SCAN, "--online"]]
    # The run does not leave the process online: a later run in it stays offline.
    assert code_security.ONLINE_ENV not in os.environ


@pytest.mark.network
def test_the_real_osv_knows_lodash_4_17_20() -> None:
    package = osv.Package("javascript", "lodash", "4.17.20", "package-lock.json", 1)

    pairs = osv.lookup([package])

    assert "CVE-2021-23337" in {alias for _, advisory in pairs for alias in advisory.aliases}
