"""A zero CTest exit can mean no tests were selected, or every test was skipped."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from sdetkit import doctor, doctor_tools
from sdetkit.front_door import project_checks
from sdetkit.gates import gate, gate_config

# CTest 3.31 includes skipped cases in its summary denominator but omits disabled ones.
PASS = "1/1 Test #1: single ...........................   Passed    0.00 sec"
SKIP = "1/1 Test #2: absent ...........................***Skipped   0.00 sec"
DISABLED = "1/1 Test #3: ignored ..........................***Not Run (Disabled)   0.00 sec"
SUMMARY = "100% tests passed, 0 tests failed out of 1"
GREEN = f"Test project /project/build\n{PASS}\n\n{SUMMARY}\n"
FAILURE = (
    "1/1 Test #1: check_result .....................***Failed    0.01 sec\n"
    "0% tests passed, 1 tests failed out of 1\n"
)
EMPTY = "No tests were found!!!\n"
# CTest only numbers one attempt in a --repeat run, even when the retry succeeds.
RETRIED = (
    "1/1 Test #1: flake ............................***Failed    0.02 sec\n"
    "    Start 1: flake\n"
    "    Test #1: flake ............................   Passed    0.03 sec\n"
    f"{SUMMARY}\n"
)


class Run(NamedTuple):
    stdout: str
    stderr: str = ""
    rc: int = 0
    command: str = "ctest --test-dir build"


def _reports(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *runs: Run,
    extra_steps: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    (root / "CMakeLists.txt").write_text("project(sample)\nenable_testing()\n", encoding="utf-8")
    workflow = root / ".github/workflows/test.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        + "".join(f"      - run: {run.command}\n" for run in runs)
        + extra_steps,
        encoding="utf-8",
    )
    monkeypatch.chdir(root)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name, *a, **kw: name if name == "ctest" else None
    )
    outputs = {
        ("ctest --test-dir ." if run.command == "ctest" else run.command): run for run in runs
    }

    def run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        assert cwd == root
        result = outputs[" ".join(cmd)]
        return {
            "cmd": cmd,
            "rc": result.rc,
            "ok": result.rc == 0,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }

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
    ("result", "decision"),
    [
        pytest.param(Run(GREEN), "SHIP", id="executed"),
        pytest.param(Run(FAILURE, "Errors while running CTest", 8), "NO_SHIP", id="failure"),
        pytest.param(Run(FAILURE), "NO_SHIP", id="masked-failure"),
        pytest.param(Run(RETRIED, command="ctest --repeat until-pass:3"), "NO_SHIP", id="retried"),
        pytest.param(
            Run(f"{PASS[4:]}\n{PASS}\n{SUMMARY}", command="ctest --repeat until-fail:2"),
            "SHIP",
            id="repeated-pass",
        ),
        pytest.param(Run(""), "NOT_RUN", id="missing"),
        pytest.param(Run("Test project /project/build\n", EMPTY), "NOT_RUN", id="empty"),
        pytest.param(
            Run("", EMPTY + "Errors while running CTest\n", 8, "ctest --no-tests=error"),
            "NOT_RUN",
            id="strict-empty",
        ),
        pytest.param(
            Run("  Test #1: single\n\nTotal Tests: 1", command="ctest -N"), "NOT_RUN", id="list"
        ),
        pytest.param(
            Run('{"kind":"ctestInfo","tests":[]}', command="ctest --show-only=json-v1"),
            "NOT_RUN",
            id="show-only",
        ),
        pytest.param(Run(SUMMARY), "NOT_RUN", id="summary-only"),
        pytest.param(Run(PASS), "NOT_RUN", id="no-summary"),
        pytest.param(Run(f"{SKIP}\n{SUMMARY}"), "NOT_RUN", id="skipped"),
        pytest.param(Run(DISABLED, EMPTY), "NOT_RUN", id="disabled"),
        pytest.param(Run(GREEN.replace("out of 1", "out of 0")), "NOT_RUN", id="zero"),
        pytest.param(Run(GREEN.replace("out of 1", "out of 2")), "NOT_RUN", id="wrong-total"),
        pytest.param(Run(GREEN.replace("out of 1", "out of ?")), "NOT_RUN", id="bad-total"),
        pytest.param(Run(GREEN.replace("1/1", "1/2")), "NOT_RUN", id="interrupted"),
    ],
)
def test_ctest_requires_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    result: Run,
    decision: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, result)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision
    assert fast["steps"][0]["id"] == "tests:cpp"
    if decision == "NOT_RUN":
        assert "CTest" in fast["steps"][0]["environment_problem"]
        assert not diagnosis["findings"] and not project_checks._findings(fast)


@pytest.mark.parametrize(
    ("second", "total", "decision"),
    [
        (SKIP, 2, "REVIEW"),
        (DISABLED, 1, "REVIEW"),
        (PASS, 2, "NOT_RUN"),  # repeated test identity
        (PASS.replace("#1: single", "#2: second"), 2, "SHIP"),
    ],
    ids=["partial-skip", "partial-disabled", "duplicate", "two-passes"],
)
def test_ctest_accounts_for_every_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second: str,
    total: int,
    decision: str,
) -> None:
    rows = [
        PASS.replace("1/1", "1/2"),
        second.replace("1/1", "2/2"),
        SUMMARY.replace("out of 1", f"out of {total}"),
    ]
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, Run("\n".join(rows)))
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision


@pytest.mark.parametrize(
    ("later", "rc", "decision"),
    [(GREEN, 0, "NOT_RUN"), (FAILURE, 8, "NO_SHIP"), (FAILURE, 0, "NO_SHIP")],
    ids=["pass", "failure", "masked-failure"],
)
def test_ctest_invocations_cannot_fill_gaps_for_each_other(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    later: str,
    rc: int,
    decision: str,
) -> None:
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        Run("", EMPTY),
        Run(later, rc=rc, command="ctest --test-dir other"),
    )
    assert len(fast["steps"][0]["chain"]) == 2
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision


def test_release_does_not_reuse_an_older_empty_ctest_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        gate, "git_provenance", lambda root: {"head_sha": "d" * 40, "tree_clean": True}
    )
    fast, _ = _reports(tmp_path, monkeypatch, capsys, Run(GREEN))
    assert fast["verdict"]["decision"] == "SHIP"
    step = fast["steps"][0]
    step["stdout"], step["stderr"] = "", EMPTY
    artifact = tmp_path / "fast.json"
    artifact.write_text(json.dumps(fast), encoding="utf-8")
    reused, reason = gate._reused_fast_step(artifact, tmp_path)
    assert reused is None and "CTest" in reason


@pytest.mark.parametrize(
    ("result", "decision"),
    [
        (Run(GREEN.replace("Passed", "NotPassed")), "NOT_RUN"),
        (Run(GREEN.replace("single", "single ***Failed previously")), "SHIP"),
        (Run("    Test #1: single ....***Failed 0.00 sec\n" + GREEN), "NO_SHIP"),
        (Run("    Test #1: single ....***Timeout 0.00 sec\n" + GREEN), "NO_SHIP"),
    ],
)
def test_ctest_matches_the_outcome_instead_of_the_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    result: Run,
    decision: str,
) -> None:
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, result)
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision


@pytest.mark.parametrize(("rc", "mixed"), [(8, False), (0, False), (8, True), (0, True)])
def test_ctest_missing_binary_does_not_hide_real_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    rc: int,
    mixed: bool,
) -> None:
    rows = (
        (FAILURE.splitlines()[0] if mixed else PASS).replace("1/1", "1/2")
        + "\n2/2 Test #3: unbuilt ..........................***Not Run   0.00 sec\n"
        + ("0% tests passed, 2 tests failed" if mixed else "50% tests passed, 1 tests failed")
        + " out of 2\nThe following tests FAILED:\n"
        + ("  1 - check_result (Failed)\n" if mixed else "")
        + "  3 - unbuilt (Not Run)\n"
    )
    fast, diagnosis = _reports(
        tmp_path, monkeypatch, capsys, Run(rows, "Unable to find executable: ./unbuilt\n", rc)
    )
    decision = "NO_SHIP" if mixed else "NOT_RUN"
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision


@pytest.mark.parametrize(
    ("runs", "decision"),
    [
        ((), "NOT_RUN"),
        ((Run(GREEN),), "NOT_RUN"),
        ((Run(FAILURE, rc=8),), "NO_SHIP"),
    ],
    ids=["unresolved-only", "passing-sibling", "failing-sibling"],
)
def test_unresolved_ctest_selection_cannot_be_silently_omitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    runs: tuple[Run, ...],
    decision: str,
) -> None:
    # The second selection may fail even when the first passed. Do not guess
    # its directory or rerun it at the root after rejecting the relative path.
    fast, diagnosis = _reports(
        tmp_path,
        monkeypatch,
        capsys,
        *runs,
        extra_steps=(
            "      - run: ctest --test-dir ../build -R other\n        working-directory: build\n"
        ),
    )
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision
    if decision == "NOT_RUN":
        for report in (fast, diagnosis):
            assert "ctest" in " ".join(report["verdict"]["reasons"]).lower()


@pytest.mark.parametrize("fails", [False, True])
def test_bare_ctest_alongside_scoped_command_runs_at_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fails: bool,
) -> None:
    # The workflow omits --test-dir on its second invocation.
    root = Run(FAILURE if fails else GREEN, rc=8 if fails else 0, command="ctest")
    fast, diagnosis = _reports(tmp_path, monkeypatch, capsys, Run(GREEN), root)
    decision = "NO_SHIP" if fails else "SHIP"
    assert fast["verdict"]["decision"] == diagnosis["verdict"]["decision"] == decision
    # Commands within a stage are sorted. The first failure stops the chain.
    chain = fast["steps"][0]["chain"]
    assert {"cmd": ["ctest", "--test-dir", "."], "rc": root.rc} in chain
    if not fails:
        assert len(chain) == 2
        assert {"cmd": ["ctest", "--test-dir", "build"], "rc": 0} in chain
