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


@pytest.mark.parametrize(
    "empty", [{}, {"vulns": []}, {"next_page_token": ""}, {"vulns": [], "nextPageToken": ""}]
)
def test_empty_osv_results_keep_the_next_hit_aligned(empty: dict[str, Any]) -> None:
    other = osv.Package("python", "idna", "3.10", "requirements.txt", 1)
    target = osv.Package("javascript", "lodash", "4.17.20", "package-lock.json", 1)
    hit = {"id": LODASH_ADVISORY["id"], "modified": "2024-03-01T00:00:00Z"}

    def fetch(url: str, body: bytes | None) -> dict[str, Any]:
        if body is not None:
            return {"results": [empty, {"vulns": [hit]}]}
        assert url == osv.VULN_URL.format(id=hit["id"])
        return {**LODASH_ADVISORY, "modified": hit["modified"]}

    [(package, advisory)] = osv.lookup([other, target], fetch=fetch)
    assert package == target and advisory.id == hit["id"]
    assert advisory.fixed == ["4.17.21"]


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"results": [{}], "error": "incomplete"},
        {"results": []},
        {"results": [None]},
        {"results": [False]},
        {"results": [[]]},
        {"results": [{"error": "quota exceeded"}]},
        {"results": [{"vulnerabilities": []}]},
        {"results": [{"vulns": None}]},
        {"results": [{"vulns": {}}]},
        {"results": [{"vulns": "invalid"}]},
        {"results": [{"vulns": [], "next_page_token": "unread"}]},
        {"results": [{"nextPageToken": "unread"}]},
        {"results": [{"vulns": [None]}]},
        {"results": [{"vulns": [{}]}]},
        {"results": [{"vulns": [{"id": 4}]}]},
        {"results": [{"vulns": [{"id": "  "}]}]},
        {"results": [{"vulns": [{"id": "A"}, {"id": ""}]}]},
    ],
)
def test_invalid_osv_batches_are_not_clean_lookups(answer: Any) -> None:
    package = osv.Package("javascript", "lodash", "4.17.20", "package-lock.json", 1)

    def fetch(url: str, body: bytes | None) -> Any:
        assert url == osv.QUERY_URL
        return answer

    with pytest.raises(osv.OsvError, match="OSV"):
        osv.lookup([package], fetch=fetch)


@pytest.mark.parametrize(
    "detail",
    [
        None,
        {},
        {"id": "another-advisory", "database_specific": {"severity": "LOW"}},
        {"id": "A", "error": "incomplete"},
        {"id": "A", "aliases": "CVE-2021-23337"},
        {"id": "A", "database_specific": ["LOW"]},
        {"id": "A", "summary": {"message": "invalid"}},
        {"id": "A", "affected": [None]},
        {"id": "A", "affected": [{"package": {"name": 5}}]},
        {
            "id": "A",
            "affected": [{"package": {"name": "lodash"}, "ranges": [{"events": [{"fixed": 3}]}]}],
        },
        {"id": "A", "affected": [{"package": {"name": "lodash"}, "ranges": ["x"]}]},
    ],
)
def test_malformed_or_mismatched_osv_details_are_unusable(detail: Any) -> None:
    package = osv.Package("javascript", "lodash", "4.17.20", "package-lock.json", 1)

    def fetch(url: str, body: bytes | None) -> Any:
        return {"results": [{"vulns": [{"id": "A"}]}]} if body is not None else detail

    with pytest.raises(osv.OsvError, match="OSV"):
        osv.lookup([package], fetch=fetch)


def test_sparse_osv_details_retain_the_confirmed_advisory() -> None:
    package = osv.Package("rust", "smallvec", "1.6.0", "Cargo.lock", 1)
    hit = {"id": "RUSTSEC-2021-0003"}

    def fetch(url: str, body: bytes | None) -> dict[str, Any]:
        return {"results": [{"vulns": [hit]}]} if body is not None else hit

    [(found, advisory)] = osv.lookup([package], fetch=fetch)
    assert (found, advisory.id) == (package, hit["id"])
    assert osv.severity(advisory) == "error"


def test_one_unknown_osv_result_leaves_the_online_scan_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def partial(url: str, body: bytes | None) -> dict[str, Any]:
        assert body
        size = len(json.loads(body)["queries"])
        return {"results": [{}] * (size - 1) + [None]}

    monkeypatch.setattr(osv, "_fetch", partial)
    with pytest.raises(sg.SecurityScanError, match="online dependency scan failed"):
        sg.run_security_scan(
            _project(tmp_path), allowlist_path=tmp_path / "none.json", online=True, sbom_output=None
        )


def test_online_coordinates_preserve_registry_spelling_and_ignore_workspace_paths(
    tmp_path: Path,
) -> None:
    packages = {
        "node_modules/is_number": {"version": "1.2.3"},
        "node_modules/@team/scoped.pkg": {"version": "2.0.0"},
        "node_modules/@team/local": {"link": True, "resolved": "packages/local"},
        "packages/local": {"name": "@team/local", "version": "1.0.0"},
        "packages/local/node_modules/nested_dep": {"version": "1.0.1"},
    }
    (tmp_path / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8"
    )
    module = "github.com/BurntSushi/toml"
    (tmp_path / "go.mod").write_text(f"require {module} v1.2.1\n", encoding="utf-8")
    (tmp_path / "go.sum").write_text(f"{module} v1.2.1 h1:sample\n", encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname="serde_json"\nversion="1.0.90"\nsource="registry+https://example.org"\n',
        encoding="utf-8",
    )
    fake = FakeOsv()
    osv.known_vulnerabilities(tmp_path, fetch=fake)
    [(_, payload)] = fake.calls
    assert sorted(q["package"]["name"] for q in payload["queries"]) == sorted(
        ["is_number", "@team/scoped.pkg", "nested_dep", module, "serde_json"]
    )


@pytest.mark.parametrize(
    "name", ["https://sample:placeholder@example.org/feed", "../invalid", "bad\nname"]
)
def test_unsafe_package_coordinates_are_never_sent_or_echoed(tmp_path: Path, name: str) -> None:
    packages = {"node_modules/example": {"name": name, "version": "1.0.0"}}
    (tmp_path / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8"
    )
    fake = FakeOsv()
    with pytest.raises(ValueError, match="package-lock.json") as caught:
        osv.known_vulnerabilities(tmp_path, fetch=fake)
    assert fake.calls == []
    assert name not in str(caught.value) and "placeholder" not in str(caught.value)


def test_unsafe_license_coordinates_are_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit import depsdev, lockfiles

    packages = {
        "node_modules/example": {
            "name": "https://sample:placeholder@example.org/feed",
            "version": "1.0.0",
        }
    }
    (tmp_path / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8"
    )
    calls = []
    monkeypatch.setattr(depsdev, "_fetch", calls.append)
    with pytest.raises(depsdev.DepsDevError) as caught:
        lockfiles.audit_provenance(tmp_path, online=True)
    assert calls == []
    assert "placeholder" not in str(caught.value)


def test_python_epoch_is_queried_verbatim(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("idna==1!3.10\n", encoding="utf-8")
    fake = FakeOsv()
    osv.known_vulnerabilities(tmp_path, fetch=fake)
    [(_, payload)] = fake.calls
    assert payload["queries"] == [
        {"package": {"name": "idna", "ecosystem": "PyPI"}, "version": "1!3.10"}
    ]


@pytest.mark.parametrize("spec", ["3.*", "3.4.*", "3.4.* ; python_version < '4'"])
def test_python_wildcard_is_not_an_exact_lookup(tmp_path: Path, spec: str) -> None:
    (tmp_path / "requirements.txt").write_text(f"idna=={spec}\n", encoding="utf-8")
    fake = FakeOsv()
    assert osv.known_vulnerabilities(tmp_path, fetch=fake) == []
    assert fake.calls == []


def test_advisory_consent_is_scoped_to_one_run(tmp_path: Path, monkeypatch) -> None:
    from sdetkit.front_door import attack, code_security, common, dependencies

    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    (tmp_path / "requirements.txt").write_text("idna==3.10\n", encoding="utf-8")
    commands = []

    def capture(ctx, args, *, name):
        commands.append(list(args))
        assert "SDETKIT_ONLINE" not in os.environ
        return None, [], None

    monkeypatch.setattr(common, "run_report", capture)
    for flags in (["--online-advisories"], [], ["--online"]):
        attack.main(
            [
                "--root",
                str(tmp_path),
                "--lane",
                "code_security",
                "--lane",
                "dependencies",
                "--out",
                str(tmp_path / "out"),
                *flags,
            ]
        )
    assert commands == [
        [*code_security.SCAN, "--online"],
        dependencies.AUDIT,
        code_security.SCAN,
        dependencies.AUDIT,
        [*code_security.SCAN, "--online"],
        [*dependencies.AUDIT, "--online"],
    ]


def test_license_requests_preserve_registry_identity(tmp_path: Path, monkeypatch):
    from sdetkit import depsdev, lockfiles

    (tmp_path / "go.mod").write_text(
        "module example.org/a\nrequire\tgithub.com/BurntSushi/toml v1.4.0\n", encoding="utf-8"
    )
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname="serde_json"\nversion="1.0.90"\nsource="registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    seen = []

    def capture(rows):
        seen.extend(rows)
        return {}

    monkeypatch.setattr(depsdev, "licenses", capture)
    lockfiles.audit_provenance(tmp_path, online=True)
    assert sorted(seen) == [
        ("go", "github.com/BurntSushi/toml", "v1.4.0"),
        ("rust", "serde_json", "1.0.90"),
    ]


@pytest.mark.parametrize("severity", ["info", "warn", "error"])
def test_online_advisory_fix_is_rechecked_online(severity):
    from sdetkit.front_door import code_security

    item = {
        "rule_id": "SEC_DEP_VULN",
        "severity": severity,
        "path": "package-lock.json",
        "line": 1,
        "message": "an advisory",
        "suggestion": "upgrade",
    }
    [finding] = code_security._findings([item], online=True)
    assert "--online" in finding["verify"] and "--fail-on low" in finding["verify"]
    assert "--online" not in code_security._findings([item])[0]["verify"]


def test_empty_online_answer_cannot_erase_a_confirmed_offline_hit(tmp_path: Path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("pyyaml==5.3\n", encoding="utf-8")
    monkeypatch.setattr(osv, "_fetch", FakeOsv())
    findings, _ = sg.run_security_scan(
        tmp_path, online=True, allowlist_path=tmp_path / "none", sbom_output=None
    )
    assert any(f.rule_id == "SEC_DEP_VULN" and f.severity == "error" for f in findings)
