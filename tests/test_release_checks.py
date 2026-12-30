"""The release review records evidence. A missing check cannot count as complete."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli

REV = "a" * 40
COMMAND = ("experimental", "report", "checks")


def _template() -> dict:
    result = run_cli(*COMMAND, "--init", "--revision", REV)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _check(root: Path, review: dict, revision: str = REV) -> tuple[int, dict]:
    (root / "review.json").write_text(json.dumps(review), encoding="utf-8")
    result = run_cli(
        *COMMAND, "--review", "review.json", "--revision", revision, "--format", "json", cwd=root
    )
    return result.returncode, json.loads(result.stdout)


def _complete(root: Path) -> dict:
    review = _template()
    for row in review["checks"]:
        data = ("review record for " + row["id"]).encode()
        path = root / (row["id"] + ".txt")
        path.write_bytes(data)
        row.update(
            status="pass",
            completed=list(range(row["steps"])),
            evidence=path.name,
            sha256=hashlib.sha256(data).hexdigest(),
            note="Replayed the named cases on this revision.",
        )
    return review


def test_catalog_is_available_from_the_cli_and_template() -> None:
    result = run_cli(*COMMAND, "--format", "json")
    assert result.returncode == 0, result.stderr
    catalog = json.loads(result.stdout)
    ids = [group["id"] for group in catalog["groups"]]
    assert len(set(ids)) == len(ids) >= 12
    assert sum(len(g["checks"]) for g in catalog["groups"]) >= 80
    assert all(g["evidence"] and g["fix"] and g["checks"] for g in catalog["groups"])
    assert ids == [row["id"] for row in _template()["checks"]]
    rendered = run_cli(*COMMAND, "--format", "md").stdout
    assert all(g["title"] in rendered for g in catalog["groups"])
    page = run_cli(*COMMAND, "--format", "html")
    assert page.returncode == 0 and catalog["catalog_sha256"] in page.stdout
    assert "__CATALOG_JSON__" not in page.stdout and "__CATALOG_HASH__" not in page.stdout
    assert all(g["id"] in page.stdout for g in catalog["groups"])


def test_template_requires_current_evidence_for_each_check(tmp_path: Path) -> None:
    code, report = _check(tmp_path, _template())
    assert (code, report["status"]) == (2, "INCOMPLETE")
    complete = _complete(tmp_path)
    code, report = _check(tmp_path, complete)
    assert (code, report["status"]) == (0, "COMPLETE")
    assert "SHIP" not in json.dumps(report)
    assert _check(tmp_path, complete, "b" * 40)[0] == 2
    (tmp_path / complete["checks"][0]["evidence"]).write_bytes(b"new build")
    assert _check(tmp_path, complete)[0] == 2


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "unknown", "catalog", "note", "traversal", "empty"]
)
def test_inconsistent_evidence_blocks_the_review(tmp_path: Path, change: str) -> None:
    review = _complete(tmp_path)
    rows = review["checks"]
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "unknown":
        rows[-1]["id"] = "extra"
    elif change == "catalog":
        review["catalog_sha256"] = "0" * 64
    elif change == "note":
        rows[0]["note"] = " "
    elif change == "empty":
        (tmp_path / rows[0]["evidence"]).write_bytes(b"")
        rows[0]["sha256"] = hashlib.sha256(b"").hexdigest()
    else:
        path = tmp_path.parent / (tmp_path.name + ".txt")
        path.write_bytes((tmp_path / rows[0]["evidence"]).read_bytes())
        rows[0]["evidence"] = "../" + path.name
    code, report = _check(tmp_path, review)
    assert code == 2 and report["reasons"]


def test_review_and_failure_remain_visible(tmp_path: Path) -> None:
    review = _complete(tmp_path)
    review["checks"][0]["status"] = "review"
    assert _check(tmp_path, review)[0] == 1
    review["checks"][1]["status"] = "fail"
    code, report = _check(tmp_path, review)
    assert (code, report["status"]) == (2, "BLOCKED")


@pytest.mark.parametrize("bad", [[], [0, 0], [False, 1, 2, 3, 4, 5, 6], [1.5], ["0"]])
def test_missing_or_ambiguous_steps(tmp_path: Path, bad: list) -> None:
    review = _complete(tmp_path)
    review["checks"][0]["completed"] = bad
    assert _check(tmp_path, review)[0] == 2


def test_incomplete_or_invalid_review_gives_a_diagnostic(tmp_path: Path) -> None:
    for text in ('{"status":"pass","status":"fail"}', "[1]", "{"):
        (tmp_path / "bad.json").write_text(text)
        result = run_cli(
            *COMMAND, "--review", "bad.json", "--revision", REV, "--format", "json", cwd=tmp_path
        )
        assert result.returncode == 2 and json.loads(result.stdout)["reasons"]
    assert run_cli(*COMMAND, "--init", "--revision", "short").returncode == 2
    assert run_cli(*COMMAND, "--review", "missing", "--revision", REV, cwd=tmp_path).returncode == 2


def _reports(root: Path) -> dict:
    from sdetkit import lanes
    from sdetkit.front_door.attack import RELEASE_LANES
    from sdetkit.front_door.common import engine
    from sdetkit.verdict import build_verdict

    run = {
        "command": ["pytest"],
        "cwd": ".",
        "rc": 0,
        "duration": 0.01,
        "stdout": "tests.out",
        "stderr": "tests.err",
        "interpreter": "python",
    }
    project = build_verdict(source="attack", decision="SHIP")
    project.update(
        profile="release",
        not_applicable=[],
        not_tested=[],
        skipped=[],
        lanes=[
            lanes.build_lane(
                lane=name,
                status="passed",
                engine=engine(name),
                evidence_dir="artifacts",
                tool_runs=[run],
            )
            for name in RELEASE_LANES
        ],
    )
    change = {
        "schema_version": "sdetkit.change_verification.v1",
        "change": {"head_source": "commit", "base_sha": "b" * 40, "head_sha": REV},
        "status": "VERIFIED",
        "tests": {"base_mode": "full"},
        "verdict": build_verdict(source="verify change", decision="SHIP"),
    }
    (root / "test.xml").write_text(
        '<testsuite tests="1"><testcase classname="cart" name="test"/></testsuite>'
    )
    diff = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        "test.xml",
        "--head",
        "test.xml",
        "--format",
        "json",
        cwd=root,
    )
    report = json.loads(diff.stdout)
    for side in ("base", "head"):
        change["tests"][side] = {"exit_code": 0, "outcomes": {"cart::test": "passed"}}
    change["tests"]["junit_sha256"] = {
        "base": report["base"]["files"][0]["sha256"],
        "head": report["runs"][0]["files"][0]["sha256"],
    }
    from tests.test_review_quality import _plan

    plan = _plan(root)
    plan["candidate"] = {"path": "test.xml", "sha256": report["runs"][0]["files"][0]["sha256"]}
    return {"regression": change, "qualification": project, "reports": report, "decision": plan}


def _summary(
    root: Path, reports: dict, change_status: str = "pass", revision: str = REV
) -> tuple[int, dict]:
    review = _complete(root)
    review["revision"] = revision
    for row in review["checks"]:
        if row["id"] in reports:
            data = json.dumps(reports[row["id"]]).encode()
            (root / row["evidence"]).write_bytes(data)
            row["sha256"] = hashlib.sha256(data).hexdigest()
        if row["id"] == "fixtures":
            row["status"] = change_status
    (root / "review.json").write_text(json.dumps(review))
    args = ("experimental", "report", "release", "--review", "review.json", "--revision", revision)
    result = run_cli(*args, "--format", "json", cwd=root)
    assert result.stdout, result.stderr
    record = json.loads(result.stdout)
    assert record["status"] in run_cli(*args, "--format", "md", cwd=root).stdout
    assert record["release_authorized"] is False
    return result.returncode, record


def test_release_summary_requires_machine_and_human_evidence(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"]) == (0, "READY_FOR_REVIEW")
    assert _summary(tmp_path, reports, "review")[0] == 1
    assert _summary(tmp_path, reports, "not_run")[1]["status"] == "INCOMPLETE"
    assert _summary(tmp_path, reports, "fail")[1]["status"] == "BLOCKED"


def test_failed_change_with_no_collected_tests_stays_blocked(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    change = reports["regression"]
    change["status"] = "FAILED"
    change["verdict"]["decision"] = "NO_SHIP"
    change["tests"]["head"] = {"outcomes": {}, "exit_code": 5}
    reports.pop("reports")
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"]) == (2, "BLOCKED")
    assert result["components"]["regression"] == "BLOCKED"
    assert result["components"]["reports"] == "INCOMPLETE"


@pytest.mark.parametrize("side", ["base", "head"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("exit_code", 5),
        ("exit_code", 1),
        ("exit_code", False),
        ("timed_out", True),
        ("runner_missing", True),
        ("pytest_missing", True),
        ("junit_error", "partial XML"),
        ("mode", "targeted"),
        ("collection_exit_code", 130),
        ("collection_exit_code", False),
        ("collection_errors", ["cart"]),
        ("execution_errors", ["cart::test"]),
    ],
)
def test_unfinished_run_cannot_pass_with_green_counts(
    tmp_path: Path, side: str, field: str, value: object
) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["tests"][side][field] = value
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["regression"]) == (2, "INCOMPLETE")


def test_prior_failure_can_have_a_nonzero_baseline_exit(tmp_path: Path) -> None:
    from sdetkit.release_summary import _change

    change = _reports(tmp_path)["regression"]
    change["tests"]["base"].update(exit_code=101, runner="cargo", outcomes={"cart::test": "failed"})
    change["tests"]["head"].update(exit_code=0, runner="cargo", timed_out=False)
    assert _change(change, REV) == "READY_FOR_REVIEW"


def test_bad_outcomes_preserve_the_known_failure(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["status"] = "FAILED"
    reports["regression"]["tests"]["head"]["outcomes"] = None
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"]) == (2, "BLOCKED")
    assert result["components"]["alignment"] == "INCOMPLETE"


def test_candidate_xml_must_have_the_verifier_ids_even_when_counts_match(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    for side in ("base", "head"):
        reports["regression"]["tests"][side]["outcomes"] = {"cart::other": "passed"}
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["alignment"]) == (2, "INCOMPLETE")


def test_pytest_uses_the_classname_even_when_empty(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    raw = b'<testsuite><testcase file="cart" classname="" name="test"/></testsuite>'
    (tmp_path / "test.xml").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    for side in ("base", "head"):
        tests = reports["regression"]["tests"]
        tests[side].update(runner="pytest", outcomes={"::test": "passed"})
        tests["junit_sha256"][side] = digest
    reports["reports"]["base"]["files"][0]["sha256"] = digest
    reports["reports"]["runs"][0]["files"][0]["sha256"] = digest
    reports["decision"]["candidate"]["sha256"] = digest
    assert _summary(tmp_path, reports)[1]["components"]["alignment"] == "READY_FOR_REVIEW"


def test_release_summary_joins_the_verifiers_own_xml(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports
    from tests.test_change_verifier import FIXED, _git, _repo, _verify

    reports = _reports(tmp_path)
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "src/calc/__init__.py").write_text(FIXED, encoding="utf-8")
    _git(repo, "commit", "-qam", "fix")
    head = _git(repo, "rev-parse", "HEAD").strip()
    reports["regression"] = _verify(repo, tmp_path, base=base, head=head, base_mode="full")
    out = tmp_path / "out"
    reports["reports"] = compare_reports(
        [str(out / "tests-base.xml")], [[str(out / "tests-head.xml")]]
    )
    plan = reports["decision"]
    plan["revision"] = head
    plan["candidate"] = {
        "path": "out/tests-head.xml",
        "sha256": reports["regression"]["tests"]["junit_sha256"]["head"],
    }
    rule = plan["requirements"][0]
    rule.update(behavior="Add the two arguments.", tests=["tests.test_calc::test_add"])
    rule["defective"] = {
        "path": "out/tests-base.xml",
        "sha256": reports["regression"]["tests"]["junit_sha256"]["base"],
    }
    xml = '<testsuite><testcase classname="tests.test_calc" name="test_add"/></testsuite>'
    (tmp_path / "alt.xml").write_text(xml)
    rule["valid"] = {"path": "alt.xml", "sha256": hashlib.sha256(xml.encode()).hexdigest()}
    code, result = _summary(tmp_path, reports, revision=head)
    assert (code, result["components"].get("alignment")) == (0, "READY_FOR_REVIEW"), result


@pytest.mark.parametrize(
    "defect",
    [
        "filtered",
        "stale",
        "retry",
        "empty",
        "profile",
        "no_proof",
        "invalid",
        "mismatch",
        "missing",
        "wrong_xml",
        "bad_count",
        "absent_base",
        "hidden_failure",
        "malformed",
        "missing_quality",
        "different_control",
        "false_negative",
    ],
)
def test_release_summary_cannot_hide_missing_or_contradictory_inputs(
    tmp_path: Path, defect: str
) -> None:
    data = _reports(tmp_path)
    if defect == "filtered":
        data["qualification"]["lanes"].pop()
    elif defect == "stale":
        data["regression"]["change"]["head_sha"] = "b" * 40
    elif defect == "retry":
        data["reports"]["runs"][0]["status"] = "FAILED"
    elif defect == "empty":
        data["reports"]["runs"] = []
    elif defect == "profile":
        data["qualification"]["profile"] = "default"
    elif defect == "no_proof":
        data["regression"]["tests"]["base_mode"] = "none"
    elif defect == "invalid":
        data["qualification"]["lanes"][0]["tool_runs"] = []
    elif defect == "mismatch":
        data["regression"]["verdict"]["decision"] = "NO_SHIP"
    elif defect == "wrong_xml":
        data["reports"]["runs"][0]["files"][0]["sha256"] = "0" * 64
    elif defect == "bad_count":
        data["reports"]["runs"][0]["counts"]["passed"] = 0
    elif defect == "absent_base":
        data["regression"]["tests"].pop("base")
    elif defect == "hidden_failure":
        data["reports"]["runs"][0]["comparison"]["new_failures"] = ["cart::new"]
    elif defect == "malformed":
        data["qualification"]["lanes"] = [None]
    elif defect == "missing_quality":
        data.pop("decision")
    elif defect == "different_control":
        from tests.test_review_quality import _xml

        data["decision"]["candidate"] = _xml(tmp_path, "other.xml")
    elif defect == "false_negative":
        from tests.test_review_quality import _xml

        data["decision"]["requirements"][0]["defective"] = _xml(tmp_path, "missed.xml")
    else:
        data.pop("reports")
    code, report = _summary(tmp_path, data)
    assert code == 2 and report["status"] in ("INCOMPLETE", "BLOCKED")
    assert report["reasons"]


@pytest.mark.parametrize("side", ["base", "head"])
def test_release_needs_both_process_results(tmp_path: Path, side: str) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["tests"][side].pop("exit_code")
    assert _summary(tmp_path, reports)[1]["status"] == "INCOMPLETE"


@pytest.mark.parametrize("field", ["timed_out", "skipped"])
def test_claimed_pass_cannot_hide_unexecuted_tool(tmp_path: Path, field: str) -> None:
    reports = _reports(tmp_path)
    reports["qualification"]["lanes"][0]["tool_runs"][0][field] = True
    code, result = _summary(tmp_path, reports)
    assert code == 2 and result["components"]["qualification"] == "INCOMPLETE"


def test_unreadable_retry_cannot_hide_confirmed_regression(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    comparison = reports["reports"]
    comparison["runs"][0]["status"] = "FAILED"
    comparison["runs"].append(None)
    assert _summary(tmp_path, reports)[1]["status"] == "BLOCKED"


@pytest.mark.parametrize("path", ["", " "])
def test_blank_review_is_not_a_catalog_request(tmp_path: Path, path: str) -> None:
    result = run_cli(
        *COMMAND, "--review", path, "--revision", REV, "--format", "json", cwd=tmp_path
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "INCOMPLETE"


@pytest.mark.parametrize("code", [None, False, 1, -1, 130])
def test_unexplained_exit_cannot_establish_a_release_pass(tmp_path: Path, code: object) -> None:
    reports = _reports(tmp_path)
    reports["qualification"]["lanes"][0]["tool_runs"][0]["rc"] = code
    assert _summary(tmp_path, reports)[1]["status"] == "INCOMPLETE"


def test_incomplete_lane_does_not_hide_another_failure(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    lanes = reports["qualification"]["lanes"]
    lanes[0].pop("tool_runs")
    lanes[-1]["status"] = "failed"
    assert _summary(tmp_path, reports)[1]["status"] == "BLOCKED"


@pytest.mark.parametrize("code", [2, 5, 101, 130])
def test_failed_case_does_not_prove_a_complete_baseline(tmp_path: Path, code: int) -> None:
    from sdetkit.release_summary import _change

    change = _reports(tmp_path)["regression"]
    baseline = change["tests"]["base"]
    baseline.update(exit_code=code, runner="pytest", outcomes={"cart::test": "failed"})
    assert _change(change, REV) == "INCOMPLETE"


@pytest.mark.parametrize(
    ("runner", "code", "status"),
    [
        ("pytest", 1, "READY_FOR_REVIEW"),
        ("cargo", 101, "READY_FOR_REVIEW"),
        ("cargo", 1, "INCOMPLETE"),
    ],
)
def test_baseline_failure_exit_matches_runner(
    tmp_path: Path, runner: str, code: int, status: str
) -> None:
    from sdetkit.release_summary import _change

    change = _reports(tmp_path)["regression"]
    baseline = change["tests"]["base"]
    baseline.update(exit_code=code, runner=runner, outcomes={"cart::test": "failed"})
    change["tests"]["head"]["runner"] = runner
    assert _change(change, REV) == status


@pytest.mark.parametrize("base", [None, REV, "abc", "z" * 40])
def test_review_needs_a_distinct_baseline_commit(tmp_path: Path, base: str | None) -> None:
    reports = _reports(tmp_path)
    change = reports["regression"]["change"]
    if base is None:
        del change["base_sha"]
    else:
        change["base_sha"] = base
    code, report = _summary(tmp_path, reports)
    assert (code, report["components"]["regression"]) == (2, "INCOMPLETE")
    assert "baseline commit" in str(report["reasons"])


def test_baseline_execution_error_cannot_prove_recovery(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    baseline = reports["regression"]["tests"]["base"]
    baseline.update(exit_code=1, outcomes={"cart::test": "failed"})
    reports["reports"]["base"]["counts"].update(passed=0, error=1)
    code, report = _summary(tmp_path, reports)
    assert (code, report["components"]["reports"]) == (2, "INCOMPLETE")


def test_maven_recorded_failure_is_still_a_failure_when_the_build_continues(tmp_path: Path) -> None:
    from sdetkit.release_summary import _change

    change = _reports(tmp_path)["regression"]
    baseline = change["tests"]["base"]
    head = change["tests"]["head"]
    for run in (baseline, head):
        run.update(runner="maven", command="mvn -B -fae -Dmaven.test.failure.ignore=true test")
    baseline["outcomes"]["cart::test"] = "failed"
    assert _change(change, REV) == "READY_FOR_REVIEW"
    head["outcomes"]["cart::test"] = "failed"
    assert _change(change, REV) == "REVIEW"
    baseline["outcomes"]["cart::test"] = "passed"
    assert _change(change, REV) == "BLOCKED"


def test_reused_retry_evidence_is_checked_even_when_labelled_verified(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    runs = reports["reports"]["runs"]
    runs.append({**runs[0], "run": 2})
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["reports"]) == (1, "REVIEW")


@pytest.mark.parametrize(
    "field", ["fixed", "added", "now_skipped", "added_skips", "error_to_failure"]
)
def test_primary_comparison_must_agree_with_verifier_ids(tmp_path: Path, field: str) -> None:
    reports = _reports(tmp_path)
    reports["reports"]["runs"][0]["comparison"][field] = ["cart::test"]
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["alignment"]) == (2, "INCOMPLETE")


def test_same_counts_cannot_move_a_recovery_to_another_test(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports

    reports = _reports(tmp_path)
    tests = reports["regression"]["tests"]
    for side, name in (("base", "before.xml"), ("head", "test.xml")):
        failure = "<failure/>" if side == "base" else ""
        xml = (
            '<testsuite><testcase classname="cart" name="other"/>'
            f'<testcase classname="cart" name="test">{failure}</testcase></testsuite>'
        )
        (tmp_path / name).write_text(xml)
        tests["junit_sha256"][side] = hashlib.sha256(xml.encode()).hexdigest()
    reports["decision"]["candidate"]["sha256"] = tests["junit_sha256"]["head"]
    reports["reports"] = compare_reports(
        [str(tmp_path / "before.xml")], [[str(tmp_path / "test.xml")]]
    )
    tests["head"]["outcomes"]["cart::other"] = "passed"
    tests["base"].update(exit_code=1, outcomes={"cart::test": "failed", "cart::other": "passed"})
    assert _summary(tmp_path, reports)[1]["status"] == "READY_FOR_REVIEW"
    tests["base"]["outcomes"] = {"cart::test": "passed", "cart::other": "failed"}
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"], result["components"]["alignment"]) == (
        2,
        "INCOMPLETE",
        "INCOMPLETE",
    )


@pytest.mark.parametrize("side", ["base", "head", "retry"])
def test_incomplete_shards_cannot_be_relabelled_verified(tmp_path: Path, side: str) -> None:
    reports = _reports(tmp_path)
    comparison = reports["reports"]
    runs = comparison["runs"]
    if side == "retry":
        runs.append({**runs[0], "run": 2, "files": [{"sha256": "c" * 64, "tests": 1}]})
    (comparison["base"] if side == "base" else runs[-1])["reason"] = "missing shard"
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["reports"]) == (2, "INCOMPLETE")


def test_comparison_cannot_suppress_a_skipped_baseline(tmp_path: Path) -> None:
    from sdetkit.release_summary import _comparison

    comparison = _reports(tmp_path)["reports"]
    base = comparison["base"]
    base["counts"]["skipped"] = 1
    base["files"][0]["tests"] = 2
    assert _comparison(comparison) == "REVIEW"


def test_pytest_recovery_with_file_fallback_uses_junit_comparison_ids(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports

    reports = _reports(tmp_path)
    tests = reports["regression"]["tests"]
    for side, name in (("base", "before.xml"), ("head", "test.xml")):
        failure = "<failure/>" if side == "base" else ""
        xml = f'<testsuite><testcase file="cart" classname="" name="test">{failure}</testcase></testsuite>'
        (tmp_path / name).write_text(xml)
        tests[side].update(
            runner="pytest",
            exit_code=int(side == "base"),
            outcomes={"::test": "failed" if side == "base" else "passed"},
        )
        tests["junit_sha256"][side] = hashlib.sha256(xml.encode()).hexdigest()
    reports["decision"]["candidate"]["sha256"] = tests["junit_sha256"]["head"]
    reports["reports"] = compare_reports(
        [str(tmp_path / "before.xml")], [[str(tmp_path / "test.xml")]]
    )
    assert reports["reports"]["runs"][0]["comparison"]["fixed"] == ["cart::test"]
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"]) == (0, "READY_FOR_REVIEW")
