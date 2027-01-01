"""Compare seeded CTest runs. XML gives outcomes, start lines give execution order."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from .. import lanes
from ..junit import ReportError, read_report
from ..repo_model import RepoModel, TestSuite
from ..suite_readers import CTestResults, ctest_build_steps, unresolved_ctest
from .shuffled import RUN_TIMEOUT, JsonObject, Runner, ShuffledRuns


def _serial(command: list[str]) -> list[str]:
    """Keep literal selections. Remove parallelism so start order is reproducible."""
    argv = [command[0]]
    options = iter(command[1:])
    for flag in options:
        if flag in {
            "-V",
            "-VV",
            "--verbose",
            "--extra-verbose",
            "--output-on-failure",
            "--no-tests=error",
        }:
            argv.append(flag)
        elif flag in {"--test-dir", "-C", "--build-config", "-R", "-E", "-L", "-LE"}:
            value = next(options, "")
            if not value or value.startswith("-"):
                return []
            argv.extend((flag, value))
        elif flag in {"-j", "--parallel"}:
            if not next(options, "").isdecimal():
                return []
        elif not re.fullmatch(r"-j\d+", flag):
            return []
    return [*argv, "-j1"]


def selections(model: RepoModel) -> tuple[list[list[str]], str]:
    if gap := unresolved_ctest(model):
        return [], gap
    if len(model.test_suites) != 1 or model.test_suites[0].working_directory != ".":
        return [], "CTest order checks need one suite at the repository root."
    commands = []
    for command in model.test_suites[0].argv():
        if command and command[0] == "cmake":
            continue
        if not CTestResults.applies(command) or not (serial := _serial(command)):
            return [], "CTest cannot reliably shuffle this selection: " + shlex.join(command)
        commands.append(serial)
    if not commands:
        return [], "No CTest selection was found."
    # Earlier CTest releases may silently ignore the seed option.
    try:
        help_text = subprocess.run(
            ["ctest", "--help"],
            cwd=model.root,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        if "--schedule-random-seed" in help_text.stdout:
            return commands, ""
    except subprocess.TimeoutExpired:
        return [], "ctest --help timed out before reporting seed support."
    except subprocess.CalledProcessError as exc:
        return [], f"ctest --help exited with code {exc.returncode}. Check the CTest installation."
    except OSError:
        return [], "Could not start ctest --help. Check that CTest is executable on PATH."
    except (UnicodeError, subprocess.SubprocessError):
        return [], "Could not read the result of ctest --help. Check the CTest installation."
    return [], "Reproducible test order requires CTest 4.1 or newer."


def prepare(model: RepoModel, workspace: Path, attempt: Path) -> tuple[list[JsonObject], str]:
    """Run the project's validated build once, before comparing any CTest orders."""
    steps = ctest_build_steps(model.root, model.test_suites[0])
    if not steps:
        return (
            [],
            "CTest requires matching literal CMake configure and build commands for each selection.",
        )
    runs: list[JsonObject] = []
    for i, step in enumerate(steps, 1):
        try:
            run = lanes.run_tool(
                step, cwd=workspace, evidence_dir=attempt, name=f"prepare-{i}", timeout=RUN_TIMEOUT
            )
        except (OSError, UnicodeError) as exc:
            return runs, f"Could not complete CMake preparation: {exc}"
        runs.append(run)
        if run["rc"] != 0:
            problem = "timed out" if run["rc"] is None else f"exited with code {run['rc']}"
            return runs, f"CMake preparation {problem}: {shlex.join(step)}"
    return runs, ""


def runner(suite: TestSuite, base: list[str]) -> Runner:
    def run(**kwargs: Any) -> JsonObject:
        path: Path = kwargs["junit_path"]
        command = [*base, *kwargs["test_args"]]
        replay = shlex.join(command)
        result: JsonObject = {"command": replay, "exit_code": 127, "outcomes": {}}
        argv = [*command, "--output-junit", str(path.resolve())]
        result["argv"] = argv
        try:
            completed = subprocess.run(
                argv,
                cwd=kwargs["workspace"],
                env=kwargs["environment"],
                timeout=kwargs["timeout_seconds"],
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
            )
        except subprocess.TimeoutExpired:
            result["timed_out"] = True
            return result
        except OSError as exc:
            result["environment_problem"] = f"Could not start CTest: {exc}"
            return result
        output = completed.stdout + "\n" + completed.stderr
        result.update(
            exit_code=completed.returncode,
            order_log=output,
            output_tail=output[-kwargs["output_tail_chars"] :],
        )
        proof = CTestResults(suite, replay)
        failed = not proof.read(command, completed.stdout, completed.stderr)
        if proof.problem:
            result["environment_problem"] = proof.problem.reason
        try:
            report = read_report(path)
        except ReportError:
            result["environment_problem"] = "CTest did not produce a valid JUnit report."
            if failed:
                result["build_failure"] = "CTest reported failed tests."
            return result

        # CTest writes JUnit in discovery order even when the actual run was shuffled.
        started = re.findall(r"^\s*Start\s+\d+: (.+)$", completed.stdout, re.MULTILINE)
        result["outcomes"] = report.outcomes
        if len(report.cases) != len(report.outcomes):
            result["environment_problem"] = "CTest returned duplicate test identities."
            return result
        names = {
            str(case.get("name")): key
            for case, key in zip(report.cases, report.outcomes, strict=True)
        }
        if failed != ("failed" in report.outcomes.values()):
            result["environment_problem"] = "CTest output disagrees with JUnit failures."
            if failed:
                result["build_failure"] = "CTest reported failed tests."
        elif (
            len(started) != len(report.outcomes)
            or len(names) != len(report.outcomes)
            or set(started) != names.keys()
            or report.errors
            or "skipped" in report.outcomes.values()
            or (not failed and proof.executed != len(started))
        ):
            result["environment_problem"] = (
                "CTest could not confirm a complete order for the selected tests."
            )
        else:
            result["outcomes"] = {names[name]: report.outcomes[names[name]] for name in started}
        return result

    return run


def order_problem(result: ShuffledRuns) -> str:
    first, *later = result.finished
    baseline = first["outcomes"]
    if any(run["outcomes"].keys() != baseline.keys() for run in later):
        return "CTest reported a different test selection across runs."
    if not any(list(run["outcomes"]) != list(baseline) for run in later):
        return "No different CTest execution order was observed."
    return ""
