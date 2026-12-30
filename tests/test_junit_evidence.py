"""A successful process and a complete test report must agree."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import change_verifier as verifier
from sdetkit import changed_mutation, doctor_tools
from tests._cli_inprocess import run_cli


def _run(**changes: object) -> dict:
    return {
        "runner": "pytest",
        "pytest_missing": False,
        "timed_out": False,
        "exit_code": 0,
        "outcomes": {"cart::price": "passed"},
        "output_tail": "",
        **changes,
    }


def _decision(head: dict, base: dict | None = None) -> tuple[str, list[str]]:
    return verifier.decide(
        head_run=head,
        base_run=base,
        comparison=verifier.compare_runs(base, head),
        findings=[],
        not_imported=[],
    )


@pytest.mark.parametrize("runner", ["pytest", "node", "go", "maven", "cargo"])
def test_skipping_every_test_cannot_verify_a_change(runner: str) -> None:
    skipped = _run(runner=runner, outcomes={"cart::price": "skipped"})
    assert _decision(skipped, skipped)[0] == "NOT_RUN"
    assert _decision(skipped, _run())[0] == "REVIEW"
    assert _decision(skipped)[0] == "NOT_RUN"


def test_runner_failure_without_a_failed_case_is_not_green() -> None:
    status, reasons = _decision(_run(exit_code=1))
    assert status == "FAILED"
    assert "exit" in reasons[0] and "1" in reasons[0]


def test_unavailable_baseline_cannot_verify_a_change() -> None:
    assert _decision(_run(), _run(timed_out=True, outcomes={}))[0] == "NOT_RUN"
    assert _decision(_run(), _run(exit_code=1))[0] == "NOT_RUN"
    assert (
        _decision(_run(), _run(mode="targeted", outcomes={"cart::price": "collected"}))[0]
        == "VERIFIED"
    )


@pytest.mark.parametrize(
    ("runner", "code", "status"),
    [
        ("pytest", 1, "VERIFIED"),
        ("cargo", 101, "VERIFIED"),
        ("cargo", 1, "NOT_RUN"),
        ("pytest", 0, "NOT_RUN"),
        ("pytest", 2, "NOT_RUN"),
        ("pytest", 5, "NOT_RUN"),
        ("pytest", 130, "NOT_RUN"),
        ("pytest", None, "NOT_RUN"),
        ("pytest", True, "NOT_RUN"),
    ],
)
def test_fixed_case_needs_a_completed_baseline(runner: str, code: object, status: str) -> None:
    base = _run(runner=runner, exit_code=code, outcomes={"cart::price": "failed"})
    assert _decision(_run(runner=runner), base)[0] == status


def test_no_tests_exit_is_not_a_successful_baseline() -> None:
    assert _decision(_run(), _run(exit_code=5, outcomes={}))[0] == "NOT_RUN"
    assert _decision(_run(), _run(exit_code=5))[0] == "NOT_RUN"
    assert _decision(_run())[0] == "VERIFIED"


@pytest.mark.parametrize(
    ("code", "output", "status"),
    [
        (0, "cart.py::price\n", "VERIFIED"),
        (2, "cart.py::price\nERROR test_extra.py - ModuleNotFoundError\n", "REVIEW"),
        (4, "ImportError while loading conftest\n", "NOT_RUN"),
        (2, "cart.py::price\nInterrupted during collection\n", "NOT_RUN"),
        (5, "no tests collected\n", "NOT_RUN"),
    ],
)
def test_targeted_baseline_keeps_the_collection_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, output: str, status: str
) -> None:
    def collect(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], code, output, "")

    monkeypatch.setattr(verifier.subprocess, "run", collect)
    base = verifier.targeted_base_run(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "base.xml",
        test_args=[],
        head_run=_run(),
        timeout_seconds=30,
    )
    assert _decision(_run(), base)[0] == status
    assert base["exit_code"] == code


def test_successful_rerun_cannot_erase_interrupted_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def collect(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], 2, "cart.py::price\n", "KeyboardInterrupt")

    head = _run(outcomes={"cart::price": "skipped", "cart::other": "passed"})
    monkeypatch.setattr(verifier.subprocess, "run", collect)
    monkeypatch.setattr(verifier, "run_tests", lambda **kwargs: _run(counts={"failed": 0}))
    base = verifier.targeted_base_run(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "base.xml",
        test_args=[],
        head_run=head,
        timeout_seconds=30,
    )
    assert _decision(head, base)[0] == "NOT_RUN"
    assert base["exit_code"] == 0
    assert base["collection_exit_code"] == 2


def test_skipping_a_failing_test_is_not_recovery() -> None:
    base = _run(outcomes={"x": "passed", "y": "failed"}, exit_code=1)
    head = _run(outcomes={"x": "passed", "y": "skipped"})
    assert _decision(head, base)[0] == "REVIEW"
    assert not verifier.compare_runs(base, head)["fixed"]


def test_a_skipped_mutation_run_proves_nothing() -> None:
    assert changed_mutation.outcome(_run(outcomes={"t": "skipped"}))[0] == "not_built"
    assert changed_mutation.outcome(_run(exit_code=1))[0] == "not_built"
    assert changed_mutation.outcome(_run())[0] == "survived"


def test_a_real_pytest_run_with_no_executed_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nname="shop"\nversion="0"\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_cart.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='offline')\ndef test_cart(): pass\n"
    )
    run = verifier.run_tests(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "run.xml",
        test_args=[],
        timeout_seconds=60,
    )
    assert run["counts"] == {"skipped": 1, "failed": 0, "passed": 0}
    result = run_cli("doctor", "--no-workspace", "--format", "json", cwd=tmp_path)
    payload = json.loads(result.stdout)
    [check] = [row for row in payload["tool_runs"] if row["tool"] == "pytest"]
    assert check["status"] == "not_run", check
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert _decision(run)[0] == "NOT_RUN"


def _file(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


PASS = '<testcase classname="cart" name="price"/>'
FAIL = '<testcase classname="cart" name="price"><failure>wrong price</failure></testcase>'
SKIP = '<testcase classname="cart" name="price"><skipped/></testcase>'


def _suite(cases: str) -> str:
    return f"<testsuite>{cases}</testsuite>"


@pytest.mark.parametrize(
    "body",
    [
        _suite(FAIL + PASS),
        _suite(PASS + FAIL),
        _suite(PASS + PASS),
        '<testsuite tests="2">' + PASS + "</testsuite>",
        '<testsuite failures="1">' + PASS + "</testsuite>",
        '<testsuites><testsuite errors="1">' + PASS + "</testsuite></testsuites>",
        '<testsuite skipped="one">' + PASS + "</testsuite>",
        "<unknown>" + PASS + "</unknown>",
        _suite("<testcase/>"),
        _suite('<testcase name="x"><skipped/><error/></testcase>'),
        _suite('<testcase name="x" status="notrun"/>'),
        "<!DOCTYPE testsuite>" + _suite(PASS),
        "<testsuite>",
        "<testsuite/>",
    ],
)
def test_invalid_evidence_never_overwrites_a_failure(tmp_path: Path, body: str) -> None:
    bad = _file(tmp_path, "bad.xml", body)
    assert verifier.read_junit(bad) == {}
    good = _file(tmp_path, "good.xml", _suite(PASS))
    result = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        str(good),
        "--head",
        str(bad),
        "--format",
        "json",
    )
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["status"] == "NOT_RUN"
    assert "bad.xml" in report["reasons"][0]


def test_namespaced_errors_are_failures(tmp_path: Path) -> None:
    bad = _file(
        tmp_path,
        "fail.xml",
        '<testsuites xmlns="urn:test"><testsuite tests="1" errors="1">'
        '<testcase name="price" classname="cart"><error message="timeout"/></testcase>'
        "</testsuite></testsuites>",
    )
    assert verifier.read_junit(bad) == {"cart::price": "failed"}
    assert verifier.read_junit_failures(bad) == {"cart::price": "timeout"}


def test_compare_saved_runs_including_a_retry_and_two_shards(tmp_path: Path) -> None:
    common = _file(tmp_path, "core.xml", _suite('<testcase name="core"/>'))
    base = _file(tmp_path, "base.xml", _suite(PASS))
    failed = _file(tmp_path, "failed.xml", _suite(FAIL))
    args = (
        "experimental",
        "report",
        "junit",
        "--base",
        str(base),
        str(common),
        "--head",
        str(failed),
        str(common),
        "--head",
        str(base),
        str(common),
    )
    result = run_cli(*args, "--format", "json")
    assert result.returncode == 2
    assert result.stdout == run_cli(*args, "--format", "json").stdout
    report = json.loads(result.stdout)
    assert report["status"] == "FAILED"
    assert report["base"]["files"][0]["sha256"] == hashlib.sha256(base.read_bytes()).hexdigest()
    first, retry = report["runs"]
    assert first["comparison"]["regressions"] == ["cart::price"]
    assert retry["status"] == "VERIFIED"
    assert report["inconsistent"] == ["cart::price"]
    assert "wrong price" not in result.stdout
    assert "cart::price" in run_cli(*args).stdout
    assert "FAILED" in run_cli(*args, "--format", "md").stdout


@pytest.mark.parametrize(
    ("before", "after", "code", "status", "key"),
    [
        (FAIL, PASS, 0, "VERIFIED", "fixed"),
        (PASS + '<testcase name="more"/>', PASS, 1, "REVIEW", "missing"),
        (PASS, SKIP, 2, "NOT_RUN", "now_skipped"),
        (PASS, PASS + '<testcase name="extra"><skipped/></testcase>', 1, "REVIEW", "added_skips"),
        (FAIL.replace("failure", "error"), FAIL, 1, "REVIEW", "error_to_failure"),
        (FAIL.replace("failure", "error"), PASS, 2, "NOT_RUN", "baseline_errors"),
        (PASS, FAIL.replace("failure", "error"), 2, "FAILED", "errors"),
        (PASS, PASS + '<testcase name="extra"><failure/></testcase>', 2, "FAILED", "new_failures"),
    ],
)
def test_outcome_transitions(
    tmp_path: Path, before: str, after: str, code: int, status: str, key: str
) -> None:
    base = _file(tmp_path, "first.xml", _suite(before))
    head = _file(tmp_path, "last.xml", _suite(after))
    result = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        str(base),
        "--head",
        str(head),
        "--format",
        "json",
    )
    report = json.loads(result.stdout)
    assert (result.returncode, report["status"]) == (code, status)
    assert report["runs"][0]["comparison"][key]
    if key != "fixed":
        assert not report["runs"][0]["comparison"]["fixed"]


def test_duplicate_shards_and_unreadable_baselines(tmp_path: Path) -> None:
    path = str(_file(tmp_path, "first.xml", _suite(PASS)))
    for base, shards in [(path, [path, path]), (str(tmp_path / "missing.xml"), [path])]:
        result = run_cli(
            "experimental", "report", "junit", "--base", base, "--head", *shards, "--format", "json"
        )
        assert result.returncode == 2 and json.loads(result.stdout)["status"] == "NOT_RUN"


def test_real_pytest_teardown_error_keeps_both_causes(tmp_path: Path) -> None:
    _file(
        tmp_path,
        "test_price.py",
        "import pytest\n@pytest.fixture\ndef cart():\n    yield 1\n    raise RuntimeError('close failed')\n\ndef test_price(cart):\n    assert cart == 2\n",
    )
    run = verifier.run_tests(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "result.xml",
        test_args=[],
        timeout_seconds=60,
    )
    assert run["outcomes"] == {"test_price::test_price": "failed"}, run
    message = run["failures"]["test_price::test_price"]
    assert "assert 1 == 2" in message and "close failed" in message


def test_node_urls_and_go_compiler_output_are_bound_to_the_right_test(tmp_path: Path) -> None:
    from sdetkit import go_tests, js_tests

    uri = (tmp_path / "sub dir/a.test.js").as_uri()
    events = [
        json.dumps({"file": uri, "names": ["a"], "outcome": result})
        for result in ("failed", "passed")
    ]
    report = _file(tmp_path, "node.jsonl", "\n".join(events))
    assert js_tests.read_node_results(report, tmp_path) == {"sub dir/a.test.js::a": "failed"}
    output = "\n".join(json.dumps({"Action": "fail", "Package": "m/" + p}) for p in ("a", "b"))
    problems = go_tests.read_go_failures(
        output, "m", stderr="# m/a [m/a.test]\na.go: bad\n# m/b\nb.go: broken\n"
    )
    assert problems == {"::a": "a.go: bad", "::b": "b.go: broken"}


def test_unreadable_full_baseline_requires_a_rerun() -> None:
    for runner in ("vitest", "jest", "pytest"):
        candidate = _run(runner=runner)
        assert _decision(candidate, _run(runner=runner, outcomes={}))[0] == "NOT_RUN"


def test_reusing_a_shard_does_not_invent_a_second_failure(tmp_path: Path) -> None:
    base = _file(tmp_path, "first.xml", _suite(PASS))
    failed = _file(tmp_path, "failed.xml", _suite(FAIL))
    copy = _file(tmp_path, "copy.xml", _suite(FAIL))
    other = _file(tmp_path, "other.xml", _suite(FAIL.replace("wrong price", "second run")))

    def compare(last: Path) -> dict:
        result = run_cli(
            "experimental",
            "report",
            "junit",
            "--base",
            str(base),
            "--head",
            str(failed),
            "--head",
            str(last),
            "--format",
            "json",
        )
        assert result.returncode == 2
        return json.loads(result.stdout)

    assert not compare(copy)["repeated_failures"]
    assert compare(other)["repeated_failures"] == ["cart::price"]


def test_vitest_report_with_incomplete_results_cannot_verify_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit import js_tests

    def incomplete(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        _file(tmp_path, "base.runner.xml", '<testsuite tests="2">' + PASS + "</testsuite>")
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(js_tests, "runner_argv", lambda *args: ["vitest"])
    monkeypatch.setattr(js_tests.subprocess, "run", incomplete)
    result = js_tests.run_js_tests(
        "vitest",
        workspace=tmp_path,
        junit_path=tmp_path / "base.xml",
        test_args=[],
        timeout_seconds=20,
        environment={},
        output_tail_chars=500,
    )
    assert "inconsistent tests count" in result["junit_error"]
    assert _decision(_run(runner="vitest"), result)[0] == "NOT_RUN"


def test_repeated_baseline_option_cannot_drop_a_shard(tmp_path: Path) -> None:
    _file(tmp_path, "present.xml", _suite(PASS))
    run = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        "missing.xml",
        "--base",
        "present.xml",
        "--head",
        "present.xml",
        "--format",
        "json",
        cwd=tmp_path,
    )
    assert run.returncode == 2
    assert json.loads(run.stdout)["status"] == "NOT_RUN"
    assert "missing.xml" in run.stdout


@pytest.mark.parametrize("runner", ["pytest", "vitest"])
def test_runner_error_does_not_prove_a_fix_or_kill_a_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: str
) -> None:
    from sdetkit import js_tests
    from sdetkit.junit import read_report

    archived = tmp_path / "run.xml"
    raw = archived if runner == "pytest" else tmp_path / "run.runner.xml"

    def interrupted(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        raw.write_text(_suite(FAIL.replace("failure", "error")))
        return subprocess.CompletedProcess([], 1, "", "")

    monkeypatch.setattr(subprocess, "run", interrupted)
    if runner == "vitest":
        monkeypatch.setattr(js_tests, "runner_argv", lambda *args: ["vitest"])
        run = js_tests.run_js_tests(
            runner,
            workspace=tmp_path,
            junit_path=archived,
            test_args=[],
            timeout_seconds=20,
            environment={},
            output_tail_chars=500,
        )
    else:
        run = verifier.run_tests(
            workspace=tmp_path,
            python=sys.executable,
            junit_path=archived,
            test_args=[],
            timeout_seconds=20,
        )
    assert read_report(archived).errors == {"cart::price"}
    assert changed_mutation.outcome(run) == ("not_built", "")
    assert not verifier.proving_tests(run, _run())["proving"]
    assert _decision(_run(runner=runner), run)[0] == "NOT_RUN"


def test_mutation_requires_a_consistent_completion_exit() -> None:
    failed = _run(outcomes={"cart::price": "failed"}, exit_code=1)
    assert changed_mutation.outcome(failed) == ("killed", "cart::price")
    for code in (0, 5, 130):
        assert changed_mutation.outcome({**failed, "exit_code": code}) == ("not_built", "")


@pytest.mark.parametrize(
    ("runner", "flags", "code", "completed"),
    [
        ("maven", "-Dmaven.test.failure.ignore=true", 0, True),
        ("maven", "-Dmaven.test.failure.ignore=true", 1, False),
        ("maven", "-Dmaven.test.failure.ignore=true", 130, False),
        ("maven", "-Dmaven.test.failure.ignore=false", 0, False),
        ("maven", "", 0, False),
        ("maven", "", 1, True),
        ("pytest", "-Dmaven.test.failure.ignore=true", 0, False),
    ],
)
def test_runner_exit_policy_preserves_actual_failures(
    runner: str, flags: str, code: int, completed: bool
) -> None:
    failed = _run(
        runner=runner,
        command=f"mvn -B -fae {flags} test",
        exit_code=code,
        outcomes={"cart::price": "failed"},
    )
    passed = _run(runner=runner)
    assert _decision(passed, failed)[0] == ("VERIFIED" if completed else "NOT_RUN")
    assert _decision(failed, passed)[0] == "FAILED"
    assert changed_mutation.outcome(failed)[0] == ("killed" if completed else "not_built")


def test_copied_passing_report_cannot_verify_an_independent_retry(tmp_path: Path) -> None:
    first = str(_file(tmp_path, "first.xml", _suite(PASS)))
    copy = str(_file(tmp_path, "copy.xml", _suite(PASS)))
    result = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        first,
        "--head",
        first,
        "--head",
        copy,
        "--format",
        "json",
    )
    report = json.loads(result.stdout)
    assert (result.returncode, report["status"]) == (1, "REVIEW")
    assert "repeated shard digest" in report["reasons"][0]


@pytest.mark.parametrize("kind", ["valid", "missing", "invalid", "empty_selection"])
def test_pytest_report_diagnostic_belongs_to_the_current_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    path = _file(tmp_path, "run.xml", _suite(PASS))

    def execute(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        assert not path.exists()
        if kind == "valid":
            path.write_text(_suite(PASS), encoding="utf-8")
        elif kind == "invalid":
            path.write_text("<testsuite>", encoding="utf-8")
        return subprocess.CompletedProcess([], 5 if kind == "empty_selection" else 0, "", "")

    monkeypatch.setattr(subprocess, "run", execute)
    result = verifier.run_tests(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=path,
        test_args=[],
        timeout_seconds=10,
    )
    status, reasons = _decision(result)
    if kind in {"missing", "invalid"}:
        assert result["junit_error"] and status == "NOT_RUN"
        assert "unusable test report" in reasons[0]
    else:
        assert "junit_error" not in result
        assert status == ("VERIFIED" if kind == "valid" else "NOT_RUN")
        if kind == "empty_selection":
            assert "pytest collected no tests" in reasons[0]


@pytest.mark.parametrize(
    "body",
    [
        _suite(PASS.replace("/>", f" {flag}/>"))
        for flag in (
            'executed="false"',
            'skipped="true"',
            'disabled="1"',
            'failure="assertion"',
            'result="skipped"',
        )
    ]
    + [
        f'<testsuite tests="1" {flag}>{PASS}</testsuite>'
        for flag in ('disabled="1"', 'disabled="bad"', 'status="failed"', 'result="aborted"')
    ],
)
def test_explicit_nonexecution_or_conflicting_totals_cannot_pass(tmp_path: Path, body: str) -> None:
    from sdetkit.junit import ReportError, read_report

    path = _file(tmp_path, "input.xml", body)
    with pytest.raises(ReportError):
        read_report(path)


def test_gtest_suppressed_case_is_skipped_separately_from_runtime_skips(tmp_path: Path) -> None:
    from sdetkit.junit import read_report

    path = _file(
        tmp_path,
        "gtest.xml",
        '<testsuite tests="4" failures="1" disabled="1" skipped="1">'
        '<testcase name="a" status="run" result="completed"/>'
        '<testcase name="b" status="run" result="completed"><failure/></testcase>'
        '<testcase name="c" status="run" result="skipped"><skipped/></testcase>'
        '<testcase name="d" status="notrun" result="suppressed"/></testsuite>',
    )
    assert read_report(path).outcomes == {
        "::a": "passed",
        "::b": "failed",
        "::c": "skipped",
        "::d": "skipped",
    }


def test_display_id_does_not_hide_a_changed_owner_and_name(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports

    before = _file(tmp_path, "base.xml", _suite('<testcase classname="a::b" name="c"/>'))
    after = _file(tmp_path, "head.xml", _suite('<testcase classname="a" name="b::c"/>'))
    for path in (before, after):
        assert compare_reports([str(path)], [[str(path)]])["status"] == "VERIFIED"
    report = compare_reports([str(before)], [[str(after)]])
    assert report["status"] == "NOT_RUN"
    assert "a::b::c" in report["reasons"][0]


@pytest.mark.parametrize("partial", ["base", "head"])
@pytest.mark.parametrize("missing_first", [True, False])
def test_unreadable_shard_cannot_erase_a_confirmed_regression(
    tmp_path: Path, partial: str, missing_first: bool
) -> None:
    base = [str(_file(tmp_path, "base.xml", _suite(PASS)))]
    head = [str(_file(tmp_path, "head.xml", _suite(FAIL)))]
    retry = base[0]
    group = base if partial == "base" else head
    group.insert(0 if missing_first else 1, str(tmp_path / "missing.xml"))
    result = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        *base,
        "--head",
        *head,
        "--head",
        retry,
        "--format",
        "json",
    )
    report = json.loads(result.stdout)
    assert (result.returncode, report["status"]) == (2, "FAILED")
    assert "missing.xml" in report["reasons"][0]
    first = report["runs"][0]
    assert first["comparison"]["regressions"] == ["cart::price"]
    assert first["files"][0]["sha256"] == hashlib.sha256(_suite(FAIL).encode()).hexdigest()


def test_partial_evidence_cannot_establish_absence_addition_or_recovery(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports

    base = str(_file(tmp_path, "base.xml", _suite(FAIL + '<testcase name="old"/>')))
    head = str(
        _file(tmp_path, "head.xml", _suite(PASS + '<testcase name="new"><failure/></testcase>'))
    )
    missing = str(tmp_path / "missing.xml")
    report = compare_reports([base, missing], [[head, missing]])
    assert report["status"] == "NOT_RUN"
    diff = report["runs"][0]["comparison"]
    assert not any(diff[key] for key in ("missing", "added", "new_failures", "fixed"))


def test_mixed_baseline_requires_review_for_previously_skipped_cases(tmp_path: Path) -> None:
    from sdetkit.junit_comparison import compare_reports

    other = '<testcase name="other"/>'
    base = str(_file(tmp_path, "base.xml", _suite(SKIP + other)))
    head = str(_file(tmp_path, "head.xml", _suite(PASS + other)))
    report = compare_reports([base], [[head]])
    assert report["status"] == "REVIEW"
    assert report["runs"][0]["comparison"]["baseline_skipped"] == ["cart::price"]


def test_suppression_is_visible_to_element_based_readers(tmp_path: Path) -> None:
    from sdetkit import js_tests, tool_readers

    case = '<testcase classname="cart" name="price" status="notrun" result="suppressed"/>'
    path = _file(tmp_path, "suppressed.xml", _suite(case))
    assert js_tests.read_vitest_junit(path) == {"cart::price": "skipped"}
    result = tool_readers.read_junit(path, tmp_path, python=[sys.executable])
    assert result and result.counts == {"passed": 0, "failed": 0, "skipped": 1}


@pytest.mark.parametrize("marker", ['status="notrun"', 'result="skipped"', 'executed="false"'])
def test_an_unexecuted_failure_cannot_prove_detection(tmp_path: Path, marker: str) -> None:
    from sdetkit.junit import ReportError, read_report

    path = _file(
        tmp_path, "contradiction.xml", _suite(FAIL.replace(" name=", " " + marker + " name="))
    )
    with pytest.raises(ReportError):
        read_report(path)
