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


def _release(root: Path, *selection: str) -> dict:
    from sdetkit.front_door.attack import build_report

    return build_report(root, profile="release", only=selection)


def test_release_does_not_credit_unchecked_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    root = _project(
        tmp_path / "p",
        {
            "package-lock.json": '{"lockfileVersion":3,"packages":{"node_modules/lodash":{"version":"4.17.20"}}}'
        },
    )
    report = _release(root, "dependencies", "code_security")
    assert report["decision"] == "NOT_RUN"
    [deps] = [r for r in report["lanes"] if r["lane"] == "dependencies"]
    assert deps["status"] == lane.LANE_NOT_RUN
    assert "lodash@4.17.20" in deps["not_run_reason"]
    assert "package-lock.json" in deps["not_run_reason"]
    assert "--online" in deps["setup_command"]
    assert lane.validate_lane(deps, project_root=root) == []


def test_release_requires_evidence_even_for_a_known_package(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "pyyaml==6.0.2\n"})
    report = _release(root, "dependencies")
    assert report["decision"] == "NOT_RUN"
    assert "pyyaml@6.0.2" in report["lanes"][0]["not_run_reason"]


def test_release_preserves_a_blocker_with_other_unchecked_pins(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "reqeusts==2.0.0\nidna==3.10\n"})
    report = _release(root, "dependencies")
    assert report["decision"] == "NO_SHIP"
    [deps] = report["lanes"]
    assert deps["status"] == lane.FAILED
    assert any(f["rule_id"] == "provenance.SUSPICIOUS_NAME" for f in deps["findings"])
    assert "idna@3.10" in (deps["not_run_reason"] or "")
    assert lane.validate_lane(deps, project_root=root) == []


@pytest.mark.parametrize("change", ["none", "stale", "nonzero", "omitted"])
def test_release_needs_a_successful_lookup_of_the_current_inventory(
    tmp_path: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit import osv
    from sdetkit.front_door import code_security, common
    from sdetkit.gates import security_gate

    root = _project(tmp_path / "p", {"requirements.txt": "idna==3.10\n"})
    calls = []

    def lookup(url, data):
        calls.append(url)
        return {"results": [{}]}

    monkeypatch.setattr(osv, "_fetch", lookup)
    findings, sbom = security_gate.run_security_scan(
        root, online=True, allowlist_path=tmp_path / "none", sbom_output=None
    )
    assert calls == [osv.QUERY_URL]
    assert not findings
    if change == "omitted":
        del sbom["metadata"]["properties"]
    if change == "stale":
        (root / "requirements.txt").write_text("idna==3.9\n", encoding="utf-8")
    monkeypatch.setenv("SDETKIT_ONLINE", "1")
    monkeypatch.setattr(
        common,
        "run_report",
        lambda *a, **kw: (
            {"rc": 1 if change == "nonzero" else 0},
            [],
            {"sbom": sbom, "findings": []},
        ),
    )
    context = lane.LaneContext(root=root, evidence_dir=tmp_path / "outside", profile="release")
    scan = code_security.run(build_repo_model(root), context)
    audit = {"lane": "dependencies", "status": lane.PASSED}
    dependencies.require_advisory_evidence(root, [audit, scan])
    assert audit["status"] == (lane.PASSED if change == "none" else lane.LANE_NOT_RUN)


@pytest.mark.parametrize(
    "filename, body",
    [
        ("package-lock.json", "{invalid"),
        (
            "package-lock.json",
            '{"lockfileVersion":1,"dependencies":{"lodash":{"version":"4.17.20"}}}',
        ),
        ("package.json", '{"dependencies":{"lodash":"4.17.20"}}'),
        ("Cargo.lock", "[[package"),
        ("requirements.in", "idna==3.10\n"),
        ("requirements.txt", "idna==1!3.10\n"),
        ("requirements.txt", "idna==3.*\n"),
    ],
)
def test_unsupported_inventory_cannot_claim_a_clean_release(
    tmp_path: Path, filename: str, body: str
) -> None:
    root = _project(tmp_path / "p", {filename: body})
    result = _release(root, "dependencies")
    assert result["decision"] == "NOT_RUN"
    [audit] = result["lanes"]
    assert filename in audit["not_run_reason"]
    assert lane.validate_lane(audit, project_root=root) == []


def test_empty_inventory_needs_no_advisory_lookup(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "# no dependencies\n"})
    assert _release(root, "dependencies")["decision"] == "SHIP"


@pytest.mark.parametrize(
    "body",
    [
        '{"lockfileVersion":3,"packages":{"node_modules/example":{"version":null}}}',
        '{"lockfileVersion":3,"packages":{"node_modules/example":{}}}',
        '{"lockfileVersion":3,"packages":{"node_modules/example":{"version":"1.0.0"}},"packages":{}}',
        "[" * 2000 + "]" * 2000,
    ],
    ids=["null-version", "missing-version", "conflicting-packages", "excessive-nesting"],
)
def test_invalid_npm_inventory_keeps_release_incomplete(tmp_path: Path, body: str) -> None:
    root = _project(tmp_path / "app", {"package-lock.json": body})
    report = _release(root, "dependencies")
    assert report["decision"] == "NOT_RUN"
    assert "package-lock.json" in report["lanes"][0]["not_run_reason"]


@pytest.mark.parametrize(
    "filename,body",
    [
        ("requirements.txt", "idna===3.10"),
        ("package-lock.json", '{"packages":{"node_modules/a":{"version":"^2"}}}'),
        ("Pipfile.lock", '{"default":{"idna":{"version":"==3.*"}}}'),
        ("uv.lock", "[[package]]\\nname='idna'\\nversion='3.10'"),
        ("go.sum", "example.org/bad v1.0.0"),
        ("Cargo.lock", '[[package]]\\nname="test"\\nsource="registry+x"'),
        ("pom.xml", "<project>"),
    ],
)
def test_release_does_not_confuse_unread_and_empty_pins(tmp_path: Path, filename, body):
    root = _project(tmp_path / "p", {filename: body.replace("\\n", "\n")})
    result = _release(root, "dependencies")
    assert result["decision"] == "NOT_RUN"
    assert filename in result["lanes"][0]["not_run_reason"]


def test_online_failure_preserves_offline_blocker(tmp_path: Path, monkeypatch) -> None:
    from sdetkit.front_door import code_security, common

    root = _project(tmp_path / "p", {"requirements.txt": "pyyaml==5.3\nidna==3.10\n"})
    original = common.run_report

    def unavailable(ctx, args, *, name):
        if "--online" in args:
            return (
                {
                    "rc": 2,
                    "command": list(args),
                    "cwd": str(root),
                    "interpreter": "python",
                    "duration": 0.1,
                    "stdout": "",
                    "stderr": "lookup failed",
                },
                [],
                None,
            )
        return original(ctx, args, name=name)

    monkeypatch.setattr(common, "run_report", unavailable)
    result = _release_online(root)
    assert result["decision"] == "NO_SHIP"
    assert result["not_tested"]
    assert any(
        f["rule_id"] == "security.SEC_DEP_VULN"
        for r in result["lanes"]
        if r["lane"] == code_security.LANE_ID
        for f in r["findings"]
    )


def _release_online(root: Path) -> dict:
    from sdetkit.front_door.attack import build_report

    return build_report(
        root, profile="release", only=["code_security", "dependencies"], online_advisories=True
    )
