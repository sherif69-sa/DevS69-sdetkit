"""Reconcile planted proof claims with the pytest results, one selection at a time."""

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes, osv
from tests.contract import check_planted_proof as proof
from tests.planted_matrix import build
from tests.planted_proof import LOOKUP_PINS, PROJECTS, assert_online_detection


def _write(path: Path, cases: list[str], outcome: str = "") -> None:
    suite = ET.Element("testsuite", tests=str(len(cases)))
    for i, case in enumerate(cases):
        owner, name = case.split("::")
        element = ET.SubElement(suite, "testcase", classname=owner, name=name)
        if not i and outcome:
            ET.SubElement(element, outcome)
    ET.ElementTree(suite).write(path)


@pytest.mark.parametrize(("mode", "count"), [("default", 74), ("network", 16)])
def test_expected_plant_counts_and_exact_ids(tmp_path, mode, count):
    path = tmp_path / "report.xml"
    cases = sorted(proof.required(mode))
    catches = [case for case in cases if "::test_each_planted_defect_" in case]
    assert len(catches) == count
    assert (
        "tests.test_planted_matrix_langs::test_each_planted_defect_is_caught_by_its_lane[java-failing_test]"
        in cases
    ) == (mode == "network")
    _write(path, cases)
    assert proof.main([mode, str(path)]) == 0
    # Equal totals cannot hide a swapped language or a result from the other job.
    other = sorted(proof.required("default" if mode == "network" else "network"))
    _write(path, [other[0] if c == catches[0] else c for c in cases])
    assert proof.main([mode, str(path)]) == 1
    _write(path, cases + [catches[0]])
    assert proof.main([mode, str(path)]) == 1


@pytest.mark.parametrize("outcome", ["skipped", "error", "failure"])
@pytest.mark.parametrize("mode", ["default", "network"])
def test_only_individual_passes_count(tmp_path, capsys, mode, outcome):
    path = tmp_path / "pytest.xml"
    cases = sorted(proof.required(mode))
    _write(path, cases, outcome)
    assert proof.main([mode, str(path)]) == 1
    assert cases[0] in capsys.readouterr().err


def test_unrelated_skips_are_permitted_only_outside_the_network_selection(tmp_path):
    path = tmp_path / "pytest.xml"
    for mode, result in (("default", 0), ("network", 1)):
        _write(path, ["tests.other::test_other", *proof.required(mode)], "skipped")
        assert proof.main([mode, str(path)]) == result
        _write(path, ["tests.other::test_other", *proof.required(mode)], "failure")
        assert proof.main([mode, str(path)]) == 1


def test_dropped_control_or_unexpected_catch_invalidates_proof(tmp_path):
    path = tmp_path / "network.xml"
    cases = proof.required("network")
    assert len(cases) == 25
    _write(path, [c for c in cases if "test_the_clean_project" not in c])
    assert proof.main(["network", str(path)]) == 1
    _write(path, [*cases, *proof.required("default")])
    assert proof.main(["network", str(path)]) == 1
    _write(
        path,
        [
            *cases,
            "tests.test_planted_matrix_langs::test_each_planted_defect_is_caught_by_its_lane[java-lint_error]",
        ],
    )
    assert proof.main(["network", str(path)]) == 1


def test_missing_empty_invalid_and_contradictory_reports(tmp_path):
    path = tmp_path / "pytest.xml"
    assert proof.main(["network", str(path)]) == 1
    for xml in ("", "bad", "<testsuite/>"):
        path.write_text(xml)
        assert proof.main(["network", str(path)]) == 1
    _write(path, list(proof.required("network")))
    path.write_text(path.read_text().replace('tests="25"', 'tests="26"'))
    assert proof.main(["network", str(path)]) == 1


@pytest.mark.parametrize(
    ("project", "defect"),
    [
        pytest.param(project, defect, id=f"{project.name.lower()}-{defect.id}")
        for project in PROJECTS
        for defect in project.defects
        if defect.covered and defect.network
    ],
)
def test_lookup_limit_offline(project, defect, tmp_path, monkeypatch):
    """A lookup-only classification needs an actual offline comparison."""
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = build(tmp_path / defect.id, defect, base=project.base)
    assert LOOKUP_PINS[project.name.lower(), defect.id] in {
        (pin.name, pin.version) for pin in osv.gather(root)
    }
    [record] = lanes.run_lanes(root, only=[defect.lane]).records
    [run] = record["tool_runs"]
    scanner = {
        "code_security": ["security", "scan"],
        "dependencies": ["experimental", "provenance"],
    }[defect.lane]
    assert run["command"][1:5] == ["-m", "sdetkit", *scanner]
    assert "--online" not in run["command"] and run["rc"] == 0, run
    assert record["status"] == "passed" and not record["findings"], (
        "Recheck the offline classification before counting this case",
        record,
    )


def test_service_assignments_and_undeclared_cases(tmp_path):
    expected = {
        (language, "vulnerable_pin", "OSV") for language in ("JavaScript", "Go", "Rust", "Java")
    } | {(language, "disallowed_license", "deps.dev") for language in ("Go", "Rust", "Java")}
    assert {
        (p.name, d.id, p.source(d)) for p in PROJECTS for d in p.defects if d.network
    } == expected
    for project in PROJECTS:
        ids = [d.id for d in project.defects]
        assert len(ids) == len(set(ids))
        for d in project.defects:
            if d.covered:
                assert d.rule_prefix and d.caught_as and set(d.caught_as) <= {"failed", "review"}
    path = tmp_path / "cases.xml"
    passed = proof.required("default")
    extra = next(c for c in proof.required("network") if "[go-vulnerable_pin]" in c)
    _write(path, [*passed, extra])
    assert proof.main(["default", str(path)]) == 1
    swapped = [
        extra.replace("_langs::", "_js::") if c == extra else c for c in proof.required("network")
    ]
    _write(path, swapped)
    assert proof.main(["network", str(path)]) == 1


@pytest.mark.parametrize("case", ["vulnerable_pin", "disallowed_license"])
def test_an_unrelated_java_blocker_cannot_prove_a_lookup(monkeypatch, tmp_path, case):
    from types import SimpleNamespace

    from tests import test_planted_matrix_langs as trial
    from tests.planted_matrix_langs import JAVA

    defect = next(d for d in JAVA.defects if d.id == case)
    security = case == "vulnerable_pin"
    args = ["security", "scan"] if security else ["experimental", "provenance"]
    message = (
        "org.junit.jupiter:junit-jupiter==5.10.2 has a known vulnerability (example)"
        if security
        else "Package 'org.junit.jupiter:junit-jupiter' 5.10.2 is under GPL (deps.dev)"
    )
    record = {
        "status": "failed",
        "tool_runs": [
            {"command": ["python", "-m", "sdetkit", *args, "--online"], "rc": 0 if security else 1}
        ],
        "findings": [{"rule_id": defect.rule_prefix, "severity": "blocker", "message": message}],
    }
    monkeypatch.setattr(trial, "build", lambda *a, **kw: tmp_path)
    monkeypatch.setattr(lanes, "run_lanes", lambda root: SimpleNamespace(records=[record]))
    with pytest.raises(AssertionError, match="planted package"):
        trial.test_each_planted_defect_is_caught_by_its_lane(JAVA, defect, tmp_path, monkeypatch)


@pytest.mark.parametrize("case", ["vulnerable_pin", "disallowed_license"])
def test_lookup_requires_one_matching_blocker_and_a_completed_scan(case):
    from tests.planted_matrix_langs import JAVA

    defect = next(d for d in JAVA.defects if d.id == case)
    advisory = case == "vulnerable_pin"
    scanner = ["security", "scan"] if advisory else ["experimental", "provenance"]
    reported = (
        "org.apache.logging.log4j:log4j-core==2.14.1 has a known vulnerability (example)"
        if advisory
        else "Package 'org.mariadb.jdbc:mariadb-java-client' 3.3.2 is under LGPL (deps.dev)"
    )
    command = ["python", "-m", "sdetkit", *scanner, "--online"]
    run = {"command": command, "rc": 0 if advisory else 1}
    hit = {"rule_id": defect.rule_prefix, "severity": "blocker", "message": reported}
    hit["verify"] = " ".join(command)
    unrelated = dict(hit, message="Other package")
    record = {"tool_runs": [run], "findings": [unrelated, hit]}
    assert_online_detection("java", defect, record)
    for wrong in (
        dict(hit, message=reported.replace("2.14.1", "2.14.10").replace("3.3.2", "3.3.20")),
        dict(hit, rule_id=defect.rule_prefix + "_OTHER"),
        dict(hit, severity="minor"),
        dict(hit, verify=" ".join(command[:-1])),
    ):
        with pytest.raises(AssertionError):
            assert_online_detection("java", defect, dict(record, findings=[unrelated, wrong]))
    for bad_run in (
        dict(run, rc=2),
        dict(run, command=command[:-1]),
        dict(run, command=["other", "--online"]),
    ):
        with pytest.raises(AssertionError):
            assert_online_detection("java", defect, dict(record, tool_runs=[bad_run]))
