"""Maven can exit zero without running a test, or even after a Surefire failure."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, doctor_tools
from sdetkit.front_door import project_checks
from sdetkit.gates import gate, gate_config

PASS = "[INFO] Tests run: 23, Failures: 0, Errors: 0, Skipped: 0"
FAIL = "[ERROR] Tests run: 23, Failures: 1, Errors: 0, Skipped: 0"
SKIP = "[INFO] Tests are skipped."
PARTIAL = "[WARNING] Tests run: 977, Failures: 0, Errors: 0, Skipped: 61"
SUCCESS = "\n[INFO] BUILD SUCCESS\n"


def _reports(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdout: str,
    *,
    stderr: str = "",
    rc: int = 0,
    nested: bool = False,
    gradle_rc: int = 0,
    go_probe: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = root / "my service" if nested else root
    folder.mkdir(exist_ok=True)
    (folder / "pom.xml").write_text("<project/>", encoding="utf-8")
    if nested:
        (folder / "mvnw").touch(mode=0o755)
        (folder / "build.gradle").touch()
    if go_probe:
        (root / "go.mod").write_text("module example.org/probe\n\ngo 1.21\n", encoding="utf-8")
        (root / "probe_test.go").write_text("package probe\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    for key in ("MAVEN_OPTS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        gate_config.shutil,
        "which",
        lambda name, *a, **kw: name if name in {"mvn", "gradle", "go"} else None,
    )

    def run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        assert cwd == (
            root / "catalog"
            if cmd == ["gradle", "test"] and (root / "catalog").is_dir()
            else folder
        )
        code, out, err = rc, stdout, stderr
        if cmd == ["gradle", "test"]:
            code, out, err = gradle_rc, "Gradle test", ""
        elif cmd[:3] == ["go", "test", "-json"]:
            code = int("-shuffle=2026" in cmd)
            event = {"Package": "example.org/probe", "Action": "fail" if code else "pass"}
            out = json.dumps({**event, "Test": "TestProbe"}) + "\n" + json.dumps(event) + "\n"
        else:
            assert cmd == ["./mvnw" if nested else "mvn", "test"]
        return {"cmd": cmd, "rc": code, "ok": code == 0, "stdout": out, "stderr": err}

    def tool(cmd: list[str], cwd: Path, timeout: int | None) -> doctor_tools._Result:
        result = run(cmd, cwd)
        return doctor_tools._Result(result["rc"], result["stdout"], result["stderr"], 7)

    monkeypatch.setattr(gate, "_run", run)
    monkeypatch.setattr(doctor_tools, "_run", tool)
    gate.main(["fast", "--only", "tests", "--format", "json", "--stable-json"])
    fast = json.loads(capsys.readouterr().out)
    doctor.main(["--no-workspace", "--format", "json"])
    return fast, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "output",
    [
        SKIP,
        "[INFO] No tests to run.",
        "",
        "text quoting " + PASS,
        PASS.replace("23", "0"),
        PASS.replace("Skipped: 0", "Skipped: 23"),
        PASS.replace("Skipped: 0", "Skipped: 24"),
        PASS + ", Time elapsed: 0.32 s -- in cli.OptionTest",
        PASS + "\n[INFO] Tests run: 12, Failures: ?",
    ],
)
def test_no_complete_execution_is_not_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
) -> None:
    stale = tmp_path / "target/surefire-reports"
    stale.mkdir(parents=True)
    (stale / "TEST-old.xml").write_text(
        '<testsuite tests="1"><testcase name="old"/></testsuite>', encoding="utf-8"
    )
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, output + SUCCESS)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"
    assert fast["steps"][0]["rc"] == 0
    assert "Maven" in fast["steps"][0]["environment_problem"]
    assert "Maven" in diagnosis["verdict"]["reasons"][0]
    assert "sdetkit gate fast" in fast["next_action"]["next_command"]
    assert not diagnosis["findings"] and not project_checks._findings(fast)


@pytest.mark.parametrize(
    "summary",
    [
        FAIL,
        FAIL.replace("Failures: 1, Errors: 0", "Failures: 0, Errors: 1"),
        FAIL + ", Time elapsed: 0.32 s <<< FAILURE! -- in cli.OptionTest",
        "[ERROR] There are test failures.",
    ],
)
def test_maven_failure_survives_exit_zero_and_later_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    summary: str,
) -> None:
    stderr = f"{SKIP}\n{summary}\n" + "later output\n" * 1500 + PASS + SUCCESS
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, PASS, stderr=stderr, nested=True)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NO_SHIP"
    assert fast["steps"][0]["chain"] == [{"cmd": ["./mvnw", "test"], "rc": 0}]
    [finding] = project_checks._findings(fast)
    [problem] = diagnosis["findings"]
    assert "Maven" in finding["message"] and "Maven" in fast["verdict"]["reasons"][0]
    assert "Maven" in fast["next_action"]["first_failure"]
    assert summary.split("] ")[1].split(", Time")[0] in finding["evidence"]
    assert "maven.test.failure.ignore" in finding["fix"]
    assert problem["severity"] == "high" and problem["evidence"]["output"] == [finding["evidence"]]
    assert finding["verify"] == "'./my service/mvnw' -f 'my service/pom.xml' test"
    assert diagnosis["next_action"]["next_command"] == finding["verify"]


@pytest.mark.parametrize(
    "output",
    [
        PARTIAL,
        SKIP + "\n" + PASS,
        PASS + "\n" + PASS.replace("23", "0"),
        PASS + ", Flakes: 1",
    ],
)
def test_partial_evidence_needs_review_even_after_gradle_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, output + SUCCESS, nested=True)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "REVIEW"
    assert fast["steps"][0]["chain"][-1] == {"cmd": ["gradle", "test"], "rc": 0}
    [finding] = project_checks._review_findings(fast)
    assert finding["verify"] == "'./my service/mvnw' -f 'my service/pom.xml' test"
    assert diagnosis["next_action"]["next_command"] == finding["verify"]
    assert "Maven" in finding["message"]
    assert diagnosis["findings"][0]["severity"] == "medium"


@pytest.mark.parametrize(
    ("maven", "gradle", "expected"),
    [
        (0, 0, "SHIP"),
        (1, 0, "NO_SHIP"),
        (0, 1, "NO_SHIP"),
    ],
)
def test_only_confirmed_green_chain_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    maven: int,
    gradle: int,
    expected: str,
) -> None:
    output = "\x1b[32m" + (PARTIAL if gradle else PASS) + "\x1b[0m" + SUCCESS
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, output, rc=maven, nested=True, gradle_rc=gradle
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == expected


GOAL = "[INFO] --- surefire:3.5.4:test (default-test) @ api ---"
TIMEOUT = "[ERROR] There was a timeout in the fork"
OFFLINE = "[ERROR] Cannot access central in offline mode and the artifact x has not been downloaded from it before."
IGNORED = "[INFO] BUILD FAILURE\n[INFO] Build failures were ignored."


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (PASS + "\n" + TIMEOUT, "NOT_RUN"),
        (TIMEOUT + "\n" + FAIL, "NO_SHIP"),
        (GOAL + "\n" + PASS + "\n" + GOAL, "NOT_RUN"),
        (
            GOAL + "\n" + PASS + "\n" + GOAL + "\n" + PASS + ", Time elapsed: 0.4 s -- in Unit",
            "NOT_RUN",
        ),
        (GOAL + "\n" + PASS + "\n" + GOAL + "\n" + PASS, "SHIP"),
        (GOAL + "\n" + PASS + "\n" + GOAL + "\n[INFO] No tests to run.", "REVIEW"),
        (OFFLINE + "\n" + IGNORED, "NOT_RUN"),
        ("[ERROR] COMPILATION ERROR\n" + IGNORED, "NO_SHIP"),
        ("BUILD FAILURE\n" + PASS, "SHIP"),
    ],
)
def test_surefire_execution_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    log: str,
    expected: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, log + SUCCESS)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == expected
    if TIMEOUT in log and expected == "NOT_RUN":
        assert "timeout" in fast["next_action"]["first_failure"]
    if OFFLINE in log:
        assert "dependency:go-offline" in fast["next_action"]["next_command"]
    if "COMPILATION ERROR" in log:
        assert "--fail-never" in diagnosis["findings"][0]["fix"]["text"]


def test_missing_maven_execution_does_not_hide_a_gradle_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, SKIP + SUCCESS, nested=True, gradle_rc=1
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NO_SHIP"
    assert fast["steps"][0]["cmd"] == ["gradle", "test"]
    assert "Maven" in fast["steps"][0]["note"]
    assert diagnosis["findings"][0]["tool"] == "gradle"


def test_partial_run_is_not_labelled_a_failed_assertion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, diagnosis = _reports(tmp_path, monkeypatch, capsys, PARTIAL + SUCCESS)
    doctor.main(["--no-workspace"])
    text = capsys.readouterr().out
    assert "TEST REVIEW" in text and "FAILING TEST" not in text
    [run] = [r for r in diagnosis["tool_runs"] if r["tool"] == "tests:java"]
    assert run["status"] == "review"


def test_same_revision_cannot_reuse_an_old_maven_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provenance = {"head_sha": "d" * 40, "tree_clean": True}
    monkeypatch.setattr(gate, "git_provenance", lambda root: provenance)
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    fast, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS, nested=True)
    artifact = tmp_path / "fast.json"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is not None
    fast["steps"][0].pop("maven_tests_executed", None)
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, reason = gate._reused_fast_step(artifact, tmp_path)
    assert reused is None and "Maven" in reason
    fast["steps"] = []
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is None


def test_environment_selection_cannot_silently_reuse_maven_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provenance = {"head_sha": "e" * 40, "tree_clean": True}
    monkeypatch.setattr(gate, "git_provenance", lambda root: provenance)
    artifact = tmp_path / "fast.json"
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    original, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS)
    artifact.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setenv("MAVEN_ARGS", "-DskipTests")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is None

    monkeypatch.setenv("MAVEN_ARGS", "-Dtest=ExampleTest")
    selected, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS)
    assert "ExampleTest" not in json.dumps(selected)
    artifact.write_text(json.dumps(selected), encoding="utf-8")
    monkeypatch.delenv("MAVEN_ARGS")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is None


@pytest.mark.parametrize(
    "defect",
    [
        "missing_verdict",
        "wrong_verdict",
        "untrusted_schema",
        "missing_chain",
        "dropped_maven",
        "command",
        "failed_command",
        "boolean_exit",
        "missing_sibling",
        "failed_steps",
        "untrusted_ok",
        "dirty_flag",
        "wrong_count_type",
        "wrong_location",
        "wrong_reason",
    ],
)
def test_inconsistent_fast_evidence_forces_fresh_maven_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    defect: str,
) -> None:
    provenance = {"head_sha": "a" * 40, "tree_clean": True}
    monkeypatch.setattr(gate, "git_provenance", lambda root: provenance)
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    fast, _ = _reports(tmp_path, monkeypatch, capsys, PARTIAL + SUCCESS, nested=True)
    artifact = tmp_path / "review.json"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, _ = gate._reused_fast_step(artifact, tmp_path)
    assert reused is not None and json.loads(reused["stdout"])["verdict"]["decision"] == "REVIEW"
    [step] = fast["steps"]
    if defect == "missing_verdict":
        del fast["verdict"]
    elif defect == "wrong_verdict":
        fast["verdict"]["decision"] = "SHIP"
    elif defect == "untrusted_schema":
        fast["verdict"]["schema_version"] = "unknown"
    elif defect == "missing_chain":
        del step["chain"]
    elif defect == "dropped_maven":
        step["chain"].pop(0)
    elif defect == "command":
        step["chain"][0]["cmd"] = ["./mvnw", "help"]
    elif defect == "failed_command":
        step["chain"][0]["rc"] = 1
    elif defect == "boolean_exit":
        step["chain"][0]["rc"] = False
    elif defect == "missing_sibling":
        extra = tmp_path / "another"
        extra.mkdir()
        (extra / "build.gradle").touch()
        fast["repo"]["test_suites"].append("tests:java:another")
    elif defect == "failed_steps":
        fast["failed_steps"] = [step["id"]]
    elif defect == "untrusted_ok":
        fast["ok"] = "false"
    elif defect == "dirty_flag":
        fast["provenance"]["tree_clean"] = "false"
    elif defect == "wrong_count_type":
        step["maven_tests_executed"] = True
    elif defect == "wrong_location":
        step["working_directory"] = "."
    elif defect == "wrong_reason":
        step["environment_problem"] = "could not run"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, reason = gate._reused_fast_step(artifact, tmp_path)
    assert reused is None and reason


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (GOAL + "\n" + PASS + "\n" + PASS, "NOT_RUN"),
        (
            GOAL + "\n" + PASS + ", Time elapsed: 1 s -- in Unit\n" + PASS.replace("23", "22"),
            "NOT_RUN",
        ),
        (GOAL + "\n" + PASS + ", Time elapsed: 1 s -- in Unit\n" + PASS, "SHIP"),
        (GOAL + "\n" + PASS + "\n" + FAIL, "NO_SHIP"),
        (GOAL + "\n" + PASS + "\n" + GOAL + "\n" + PASS, "SHIP"),
        (GOAL + "\n" + PASS + "\n" + PASS + ", Time elapsed: 1 s -- in Unit", "NOT_RUN"),
    ],
)
def test_one_surefire_total_per_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
    expected: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, output + SUCCESS)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == expected
    if expected == "SHIP":
        assert fast["steps"][0]["maven_tests_executed"] == 23 * output.count(GOAL)


@pytest.mark.parametrize(
    "line",
    [
        PASS.removeprefix("[INFO] "),
        GOAL + "\n" + PASS.replace("23", "0") + ", Time elapsed: 0.1 s -- in Unit\n" + PASS,
    ],
)
def test_unsubstantiated_maven_counts_do_not_prove_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], line: str
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, line + SUCCESS)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"


def test_raw_maven_log_contradicting_cached_success_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        gate, "git_provenance", lambda root: {"head_sha": "f" * 40, "tree_clean": True}
    )
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    fast, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS)
    artifact = tmp_path / "fast.json"
    step = fast["steps"][0]
    step.update(stdout=PASS + SUCCESS, stderr="")
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is not None
    for log in (FAIL, SKIP, TIMEOUT, PASS.replace("23", "2"), PARTIAL, None):
        step["stdout"] = log
        artifact.write_text(json.dumps(fast), encoding="utf-8")
        assert gate._reused_fast_step(artifact, tmp_path)[0] is None


@pytest.mark.parametrize("defect", ["exit", "chain_exit", "chain_missing", "swapped", "directory"])
def test_gradle_sibling_must_also_prove_its_result_before_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    defect: str,
) -> None:
    monkeypatch.setattr(
        gate, "git_provenance", lambda root: {"head_sha": "f" * 40, "tree_clean": True}
    )
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "build.gradle").touch()
    fast, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS)
    artifact = tmp_path / "fast.json"
    [sibling] = [step for step in fast["steps"] if step["working_directory"] == "catalog"]
    assert fast["verdict"]["decision"] == "SHIP"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is not None
    if defect == "exit":
        sibling["rc"] = 1
    elif defect == "chain_exit":
        sibling["chain"][0]["rc"] = 1
    elif defect == "chain_missing":
        del sibling["chain"]
    elif defect == "swapped":
        sibling["chain"][0]["cmd"] = ["gradle", "help"]
    else:
        sibling["working_directory"] = "."
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, reason = gate._reused_fast_step(artifact, tmp_path)
    assert reused is None and sibling["id"] in reason


def test_maven_sibling_keeps_go_order_review_but_never_excuses_a_failed_first_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        gate, "git_provenance", lambda root: {"head_sha": "f" * 40, "tree_clean": True}
    )
    monkeypatch.delenv("MAVEN_ARGS", raising=False)
    fast, _ = _reports(tmp_path, monkeypatch, capsys, PASS + SUCCESS, go_probe=True)
    step = next(s for s in fast["steps"] if s["id"] == "tests:go")
    assert fast["verdict"]["decision"] == "REVIEW"
    assert [c["rc"] for c in step["chain"]] == [0, 1]
    artifact = tmp_path / "fast.json"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, _ = gate._reused_fast_step(artifact, tmp_path)
    assert reused and json.loads(reused["stdout"])["verdict"]["decision"] == "REVIEW"
    step["chain"][0]["rc"] = 1
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    assert gate._reused_fast_step(artifact, tmp_path)[0] is None


@pytest.mark.parametrize("printed", [PASS, FAIL])
@pytest.mark.parametrize("summary", [False, True])
def test_a_test_printing_a_report_cannot_supply_the_surefire_total(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    summary: bool,
    printed: str,
) -> None:
    # A single passing test printed a saved report. With surefire.printSummary=false
    # even the goal header is present, but no runner totals follow the test's output.
    lines = [GOAL, printed.split("] ", 1)[1]]
    if summary:
        total = PASS.replace("23", "1")
        lines.extend((total + ", Time elapsed: 0.3 s -- in ReportOutputTest", total))
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, "\n".join(lines) + SUCCESS)
    expected = "SHIP" if summary else "NOT_RUN"
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == expected
    assert fast["steps"][0].get("maven_tests_executed") == (1 if summary else None)


# Maven compiler output on a JDK that cannot target the requested Java release.
UNSUPPORTED_RELEASE = (
    "[INFO] BUILD FAILURE\n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.16.0:"
    "compile (default-compile) on project app: Fatal error compiling: "
    "error: release version 8 not supported -> [Help 1]"
)


@pytest.mark.parametrize("rc", [0, 1])
def test_unsupported_release_is_an_incomplete_maven_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    rc: int,
) -> None:
    log = "\x1b[31m" + UNSUPPORTED_RELEASE + "\x1b[0m\n"
    if not rc:
        log += "[INFO] Build failures were ignored."
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, PASS, stderr=log, rc=rc)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"
    assert "release 8" in fast["steps"][0]["environment_problem"]
    assert "JDK" in fast["next_action"]["next_command"]
    assert not diagnosis["findings"] and not project_checks._findings(fast)


@pytest.mark.parametrize(
    "failure",
    [
        FAIL,
        "[ERROR] src/Main.java:[12,4] cannot find symbol",
        "[ERROR] Failed to execute goal another:plugin:1:test (test) on project app: failed",
        "[ERROR] There are test failures.",
    ],
)
@pytest.mark.parametrize("rc", [0, 1])
def test_real_maven_failure_precedes_an_unsupported_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    rc: int,
) -> None:
    diagnostic = UNSUPPORTED_RELEASE if rc else UNSUPPORTED_RELEASE.splitlines()[-1]
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, failure + "\n" + diagnostic, rc=rc)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NO_SHIP"


def test_compiler_rejection_uses_maven_even_when_gradle_would_run_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, UNSUPPORTED_RELEASE, rc=1, nested=True
    )
    assert fast["steps"][0]["chain"] == [{"cmd": ["./mvnw", "test"], "rc": 1}]
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"
    for report in (fast, diagnosis):
        assert "./mvnw -version" in report["next_action"]["next_command"]


@pytest.mark.parametrize("gradle_rc", [0, 1])
def test_ignored_maven_compiler_rejection_without_a_build_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    gradle_rc: int,
) -> None:
    # A reactor sibling passed. Quiet Maven omitted the INFO-level failure banner.
    diagnostic = UNSUPPORTED_RELEASE.splitlines()[-1]
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, PASS, stderr=diagnostic, nested=True, gradle_rc=gradle_rc
    )
    assert fast["steps"][0]["chain"][-1] == {"cmd": ["gradle", "test"], "rc": gradle_rc}
    expected = "NO_SHIP" if gradle_rc else "NOT_RUN"
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == expected
    if not gradle_rc:
        assert "release 8" in fast["steps"][0]["environment_problem"]


@pytest.mark.parametrize("rc", [0, 1])
@pytest.mark.parametrize("prefix", ["", "[main] "])
def test_warnings_do_not_turn_a_jdk_problem_into_a_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    rc: int,
    prefix: str,
) -> None:
    diagnostic = prefix + UNSUPPORTED_RELEASE.splitlines()[-1]
    warning = "[WARNING] Good.java:[2,3] getOld() in Foo has been deprecated"
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        f"{warning}\n{PASS}\n{diagnostic}",
        rc=rc,
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == "NOT_RUN"
    assert "release 8" in fast["steps"][0]["environment_problem"]
