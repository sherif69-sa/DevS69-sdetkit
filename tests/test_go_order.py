"""A Go suite that passes in its usual order can fail in a different one (google/uuid)."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, doctor_tools, suite_readers
from sdetkit.front_door import project_checks
from sdetkit.gates import gate, gate_config
from sdetkit.repo_model import TestSuite as Suite

PLAIN = ["go", "test", "-json", "-count=1", "./..."]
PROBE = ["go", "test", "-json", "-count=1", "-shuffle=2026", "./..."]


def _event(action: str, **fields: str) -> str:
    return json.dumps({"Package": "example.com/clock", "Action": action, **fields}) + "\n"


PASS = _event("pass", Test="TestSequence") + _event("pass")
PANIC = (
    _event("output", Test="TestSequence", Output="--- FAIL: TestSequence (0.00s)\n")
    + _event("output", Test="TestSequence", Output="panic: EOF [recovered]\n")
    # A long Go stack must not push the panic out of the lane's evidence.
    + _event("output", Test="TestSequence", Output="\tclock_test.go:17\n" * 130)
    + _event("fail", Test="TestSequence")
    + _event("output", Output="FAIL\texample.com/clock\t0.010s\n")
    + _event("fail")
)


def _reports(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
    rc: int,
    *,
    directory: str = ".",
    normal: str = PASS,
    normal_rc: int = 0,
    probe: bool = True,
    stderr: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = root / directory
    folder.mkdir(exist_ok=True)
    (folder / "go.mod").write_text("module example.com/clock\n\ngo 1.21\n", encoding="utf-8")
    (folder / "clock_test.go").write_text("package clock\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name, *a, **kw: name if name == "go" else None
    )
    calls: list[list[str]] = []

    def run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        assert cwd == folder
        calls.append(cmd)
        code, text = (rc, output) if cmd == PROBE else (normal_rc, normal)
        return {
            "cmd": cmd,
            "rc": code,
            "ok": code == 0,
            "stdout": text,
            "stderr": stderr if code else "",
        }

    def tool(cmd: list[str], cwd: Path, timeout: int | None) -> doctor_tools._Result:
        result = run(cmd, cwd)
        return doctor_tools._Result(result["rc"], result["stdout"], result["stderr"], 4)

    monkeypatch.setattr(gate, "_run", run)
    monkeypatch.setattr(doctor_tools, "_run", tool)
    gate.main(["fast", "--only", "tests", "--format", "json"])
    fast = json.loads(capsys.readouterr().out)
    doctor.main(["--no-workspace", "--format", "json"])
    diagnosis = json.loads(capsys.readouterr().out)
    assert calls == ([PLAIN, PROBE] if probe else [PLAIN]) * 2
    return fast, diagnosis


@pytest.mark.parametrize("directory", [".", "service", "my service"])
def test_go_failure_only_in_another_order_needs_review_and_the_full_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    directory: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, PANIC, 1, directory=directory)

    verify = PROBE if directory == "." else ["go", "-C", directory, *PROBE[1:]]
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "REVIEW"
    assert fast["failed_steps"] == []
    assert fast["next_action"]["classification"] == "test"
    assert fast["verdict"]["next_action"] == shlex.join(verify)
    assert diagnosis["next_action"]["next_command"] == shlex.join(verify)
    [step] = fast["steps"]
    assert step["chain"] == [{"cmd": PLAIN, "rc": 0}, {"cmd": PROBE, "rc": 1}]
    assert "TestSequence" in step["review"] and "2026" in step["review"]
    [review] = project_checks._review_findings(fast)
    assert review["verify"] == review["location"]["command"] == shlex.join(verify)
    assert "panic: EOF" in review["evidence"] and "lint" not in review["fix"]
    [run] = [r for r in diagnosis["tool_runs"] if r["tool"].startswith("tests:go")]
    assert (run["command"], run["more_commands"], run["exit_code"]) == (PLAIN, [PROBE], 1)
    [finding] = diagnosis["findings"]
    assert finding["severity"] == "medium" and finding["symbol"] == "TestSequence"
    assert "2026" in finding["message"] and "panic: EOF" in finding["message"]
    assert finding["verify"] == verify


@pytest.mark.parametrize("later", ["skip", "missing"])
def test_another_test_passing_cannot_hide_a_test_lost_after_shuffling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], later: str
) -> None:
    normal = _event("pass", Test="TestLost") + PASS
    shuffled = (_event("skip", Test="TestLost") if later == "skip" else "") + PASS
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, shuffled, 0, normal=normal)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "REVIEW"
    [finding] = diagnosis["findings"]
    assert finding["symbol"] == "TestLost" and finding["verify"] == PROBE
    assert later in finding["message"] and "2026" in finding["message"]
    assert "TestLost" in fast["steps"][0]["review"]


@pytest.mark.parametrize("earlier", ["skip", "missing"])
def test_a_test_only_running_after_the_shuffle_is_also_reviewed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    earlier: str,
) -> None:
    normal = (_event("skip", Test="TestLost") if earlier == "skip" else "") + PASS
    shuffled = _event("pass", Test="TestLost") + PASS
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, shuffled, 0, normal=normal)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "REVIEW"
    [finding] = diagnosis["findings"]
    assert finding["symbol"] == "TestLost" and finding["verify"] == PLAIN
    assert earlier in finding["message"] and "usual order" in finding["message"]
    assert "2026" in finding["message"] and "TestLost" in fast["steps"][0]["review"]


@pytest.mark.parametrize(
    ("shuffled", "decision"),
    [
        (_event("pass", Test="TestSequence/seed731"), "REVIEW"),
        (_event("pass", Test="TestSequence/seed992"), "SHIP"),
        (_event("skip", Test="TestSequence/seed992"), "REVIEW"),
        ("", "REVIEW"),
    ],
)
def test_a_different_passing_subtest_cannot_cover_a_missing_or_skipped_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shuffled: str,
    decision: str,
) -> None:
    normal = _event("pass", Test="TestSequence/seed992") + PASS
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, shuffled + PASS, 0, normal=normal)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision


def test_another_case_with_the_same_parent_does_not_prove_the_original_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    normal = _event("pass", Test="TestSequence/rollback") + PASS
    shuffled = _event("pass", Test="TestSequence/commit") + PASS
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, shuffled, 0, normal=normal)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "REVIEW"
    assert "TestSequence/rollback" in fast["steps"][0]["review"]


def test_a_stable_skip_is_fine_and_verbose_output_stays_out_of_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _event("skip", Test="TestOptional") + PASS
    # Read every event before bounding the evidence retained in a report.
    events += _event("output", Output="x" * 80000)
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, events, 0, normal=events)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "SHIP"
    assert len(json.dumps(fast)) < 30000


def test_a_shuffled_assertion_keeps_the_test_location_and_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = (
        _event("output", Test="TestSequence", Output="--- FAIL: TestSequence (0.00s)\n")
        + _event("output", Test="TestSequence", Output="    clock_test.go:5: got 1, want 0\n")
        + _event("fail", Test="TestSequence")
        + _event("fail")
    )
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, output, 1)
    [finding] = diagnosis["findings"]
    assert finding["location"]["file"] == "clock_test.go"
    assert finding["location"]["line"] == 5
    assert "got 1, want 0" in fast["steps"][0]["review"]


def test_normal_failure_is_read_before_trimming_verbose_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    padding = _event("output", Output="x" * 10000 + "\n")
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        PASS,
        0,
        normal=padding + PANIC + padding,
        normal_rc=1,
        probe=False,
    )
    assert fast["next_action"]["classification"] == "test"
    assert "TestSequence" in fast["steps"][0]["stdout"]
    assert len(fast["steps"][0]["stdout"]) < 20000
    assert diagnosis["findings"][0]["symbol"] == "TestSequence"


@pytest.mark.parametrize(
    ("normal", "rc", "decision"),
    [
        ("", 0, "NOT_RUN"),
        (_event("skip", Test="TestSkipped") + _event("pass"), 0, "NOT_RUN"),
        (PANIC, 1, "NO_SHIP"),
        (PASS, 1, "NO_SHIP"),
        (_event("fail", FailedBuild="example.com/clock"), 1, "NO_SHIP"),
        (_event("fail", FailedBuild="example.com/clock"), 0, "NO_SHIP"),
    ],
)
def test_a_first_order_without_passing_tests_cannot_be_rescued_by_a_shuffle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    normal: str,
    rc: int,
    decision: str,
) -> None:
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, PASS, 0, normal=normal, normal_rc=rc, probe=False
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision
    if decision == "NO_SHIP" and rc == 0:
        assert "exit code 0" in diagnosis["findings"][0]["message"]
    if normal == PANIC:
        [finding] = diagnosis["findings"]
        assert finding["symbol"] == "TestSequence"
        assert finding["severity"] == "high" and "panic: EOF" in finding["message"]
        assert "panic: EOF" in fast["steps"][0]["stdout"]


@pytest.mark.parametrize(
    ("output", "rc", "decision"),
    [
        (PASS, 0, "SHIP"),
        ("", 0, "NOT_RUN"),
        ("", 127, "NOT_RUN"),
        ("no results\n", 2, "NOT_RUN"),
        (_event("skip", Test="TestSequence") + _event("pass"), 0, "NOT_RUN"),
        ("flag provided but not defined: -shuffle\n", 2, "NOT_RUN"),
        (
            _event("output", Output="flag provided but not defined: -test.shuffle\n")
            + _event("fail"),
            1,
            "NOT_RUN",
        ),
        (PANIC + _event("output", Output="flag provided but not defined: -shuffle\n"), 1, "REVIEW"),
        (
            PANIC + json.dumps({"Package": "example.com/clock/broken", "Action": "fail"}),
            1,
            "NO_SHIP",
        ),
        ("go: go.mod requires go >= 1.24 (running go 1.21.5)\n", 1, "NOT_RUN"),
        (
            _event("build-output", Output="# example.com/clock\n./clock.go:5:1: undefined: a\n")
            + _event("fail", FailedBuild="example.com/clock"),
            1,
            "NO_SHIP",
        ),
    ],
)
def test_a_go_shuffle_has_to_run_and_a_broken_build_still_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
    rc: int,
    decision: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, output, rc)

    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision
    if decision == "NOT_RUN":
        assert fast["steps"][0]["environment_problem"]
        [run] = [r for r in diagnosis["tool_runs"] if r["tool"] == "tests:go"]
        assert run["reason"] and run["command"] == PLAIN and run["more_commands"] == [PROBE]


def test_an_explicit_go_command_is_never_treated_as_a_second_run(tmp_path: Path) -> None:
    suite = Suite("go", ".", (" ".join(PROBE),))
    assert suite_readers.GoOrder.for_suite(suite, tmp_path, "retry") is None


def _uncached_module(name: str, line: int) -> str:
    # Go 1.25 emits build diagnostics before the package reports a setup failure.
    def build(action: str, message: str = "") -> str:
        return json.dumps({"Action": action, "ImportPath": name, "Output": message}) + "\n"

    return (
        build("build-output", "# example.com/clock\n")
        + build("build-output", f"clock.go:{line}:8: module lookup disabled by GOPROXY=off\n")
        + build("build-fail")
    )


GO_SETUP_FAILED = (
    _event("start")
    + _event("output", Output="FAIL\texample.com/clock [setup failed]\n")
    + _event("fail", FailedBuild="example.org/uncached")
)
GO_OFFLINE = _uncached_module("example.org/uncached", 8) + GO_SETUP_FAILED
GO_DOWNLOAD = "go: downloading example.org/uncached v1.2.3\n"


@pytest.mark.parametrize("shuffled", [False, True])
@pytest.mark.parametrize("multiple", [False, True])
def test_go_disabled_module_lookup_needs_setup_in_the_affected_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shuffled: bool,
    multiple: bool,
) -> None:
    offline = _uncached_module("example.org/uncached", 8)
    if multiple:
        offline += _uncached_module("example.org/other", 9)
    offline += GO_SETUP_FAILED
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        offline,
        1,
        directory="service",
        normal=PASS if shuffled else offline,
        normal_rc=0 if shuffled else 1,
        probe=shuffled,
        stderr=GO_DOWNLOAD if multiple else "",
    )

    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"
    assert fast["failed_steps"] == ["tests:go:service"]
    assert fast["next_action"]["classification"] == "environment"
    assert "GOPROXY=off" in fast["steps"][0]["environment_problem"]
    assert (
        fast["steps"][0]["next_command"]
        == "Restore the Go module cache for service from a trusted source, then: python -m sdetkit gate fast"
    )
    assert diagnosis["findings"] == []
    [run] = [r for r in diagnosis["tool_runs"] if r["tool"] == "tests:go:service"]
    assert run["status"] == "not_run" and run["exit_code"] == 1
    assert (
        run["next_command"]
        == "Restore the Go module cache for service from a trusted source, then: python -m sdetkit doctor"
    )


@pytest.mark.parametrize(
    "output",
    [
        _event("fail", Test="TestSequence") + GO_OFFLINE,
        _event("run", Test="TestInterrupted") + GO_OFFLINE,
        _event("fail") + GO_OFFLINE,
        GO_OFFLINE.replace(' "FailedBuild": "example.org/uncached"', ' "FailedBuild": "other"'),
        GO_OFFLINE.replace('"build-output"', '"output"'),
        GO_OFFLINE.replace('"build-fail"', '"unknown"'),
        GO_OFFLINE.replace('"Action": "start"', '"Action": "start", "Test": "TestStarted"'),
        GO_OFFLINE.replace('"Action": "fail"', '"Action": "fail", "Output": "panic: EOF"'),
        GO_OFFLINE.replace('"Action": "build-fail"', '"Action": "build-fail", "Test": "TestFail"'),
        GO_OFFLINE.replace('"FailedBuild": "example.org/uncached"', '"FailedBuild": null'),
        PANIC + GO_OFFLINE,
        _event("build-output", Output="# example.com/clock\n./clock.go:5:1: undefined: a\n")
        + GO_OFFLINE,
        GO_OFFLINE.replace("[setup failed]", "[build failed]"),
        GO_OFFLINE.replace(
            "module lookup disabled by GOPROXY=off", "missing go.sum entry for module"
        ),
        GO_OFFLINE.replace("example.com/clock [setup failed]", "unrelated [setup failed]"),
        GO_OFFLINE + _event("fail", Package="example.com/clock/other"),
    ],
)
def test_go_module_lookup_error_does_not_excuse_other_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
) -> None:
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        "",
        0,
        normal=output,
        normal_rc=1,
        probe=False,
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NO_SHIP"
    assert "environment_problem" not in fast["steps"][0]
    assert diagnosis["findings"]


@pytest.mark.parametrize("extra", ["", "dial tcp: i/o timeout\n"])
def test_go_module_lookup_error_does_not_hide_stderr(
    extra: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        "",
        0,
        normal=GO_OFFLINE,
        normal_rc=1,
        probe=False,
        stderr=GO_DOWNLOAD + "clock.go:32:8: undefined: missing\n" + extra,
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NO_SHIP"
    assert "environment_problem" not in fast["steps"][0]
    assert diagnosis["findings"]


@pytest.mark.parametrize("failure_run", [1, 2])
@pytest.mark.parametrize(
    ("output", "extra", "code", "setup_only"),
    [
        (GO_OFFLINE, "", 1, True),
        (_uncached_module("example.org/other", 10) + GO_OFFLINE, "", 1, True),
        (PANIC + GO_OFFLINE, "", 1, False),
        (GO_OFFLINE + _event("fail", Package="example.com/clock/other"), "", 1, False),
        (GO_OFFLINE, "clock.go:2:1: undefined: field\n", 1, False),
        (GO_OFFLINE, "", 2, False),
    ],
)
def test_go_order_lane_marks_only_proven_offline_setup_as_not_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_run: int,
    output: str,
    extra: str,
    code: int,
    setup_only: bool,
) -> None:
    import shutil
    import subprocess

    from sdetkit import lanes
    from sdetkit.front_door import flakiness, shuffled

    ctx = lanes.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    (ctx.root / "go.mod").write_text("module example.com/clock\n", encoding="utf-8")
    calls = 0

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        if calls == failure_run:
            return subprocess.CompletedProcess(args, code, output, GO_DOWNLOAD + extra)
        return subprocess.CompletedProcess(args, 0, PASS, "")

    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: "go")
    monkeypatch.setattr(subprocess, "run", run)
    record = flakiness._shuffled_lane("go", ctx)
    assert calls == (1 if failure_run == 1 else 1 + len(shuffled.SEEDS))
    assert lanes.validate_lane(record, project_root=ctx.root) == []
    if setup_only:
        assert record["status"] == "not_run"
        assert record["findings"] == []
        assert "GOPROXY=off" in record["not_run_reason"]
    else:
        assert record["status"] == "failed"
        [finding] = record["findings"]
        assert finding["rule_id"] == "flakiness.incomplete_run_failure"
        if PANIC in output:
            assert ".::TestSequence" in finding["evidence"]
