"""Run the project's own linter, type checker and tests for `sdetkit doctor`, and read the results.

The tests are pytest and every other suite the repository model names (JavaScript/TypeScript, Go,
Rust and the rest, the commands `gate fast` runs), each in its own folder; `suite_readers` reads
what their runners print.

Each tool runs the way `sdetkit gate fast` runs it: the same project interpreter
(`gates.project_env`), the same targets and arguments from the project's own configuration
(`gates.gate_config`: `[tool.sdetkit.gate]`, `[tool.ruff]`, `[tool.mypy]`, the pre-commit hooks
and tox). Doctor adds only the options that make the tool write a report a machine can read
(see `tool_readers`), and `--no-fix` so ruff changes nothing.

A tool that cannot run here (not configured, not installed, the project not importable) is
NOT RUN with the reason, never a pass. A tool that fails without output doctor can read is a
finding that quotes its output.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import pytest_subtests
from .findings import Finding, clear_caches, sort_findings
from .gates.gate_config import (
    GateConfig,
    StepPlan,
    load_gate_config,
    plan_mypy,
    plan_pytest,
    plan_ruff,
    plan_suite,
    project_test_env,
    rerun_past_collection_errors,
)
from .gates.project_env import (
    ProjectPython,
    checkout_problem,
    missing_tool_problem,
    missing_tool_setup,
    mypy_command,
    mypy_environment_problem,
    pytest_environment_problem,
    reinstall_project_command,
    resolve_project_python,
    setup_command,
    tagless_clone_problem,
    uninstalled_tool_problem,
)
from .repo_model import RepoModel, TestSuite, build_repo_model
from .security import safe_path
from .suite_readers import (
    STALE_CTEST,
    GoOrder,
    SuiteResult,
    read_suite_output,
    suite_environment_problem,
    suite_evidence,
    suite_setup_problem,
    suite_workspace,
    unresolved_ctest,
)
from .tool_readers import read_junit, read_mypy, read_ruff, read_ruff_format, ruff_format_json

# Doctor sets this for every tool it runs. A test suite that runs `sdetkit doctor` then gets the
# setup checkup only, instead of running itself again.
NO_TOOLS_ENV = "SDETKIT_DOCTOR_NO_TOOLS"

PASSED = "passed"
FAILED = "failed"
REVIEW = "review"
NOT_RUN = "not_run"
# What each setup command ends with: doctor again, once the tool can run.
RERUN = "python -m sdetkit doctor"

_MYPY_TEXT_FLAGS = (
    "--show-column-numbers",
    "--show-error-codes",
    "--no-error-summary",
    "--no-pretty",
)
_OUTPUT_TAIL_LINES = 20


@dataclass
class ToolRun:
    tool: str
    status: str
    command: list[str] = field(default_factory=list)
    # Further runs of the same tool (a repository that runs mypy more than once).
    more_commands: list[list[str]] = field(default_factory=list)
    reason: str = ""
    next_command: str = ""
    exit_code: int | None = None
    duration_ms: int = 0
    summary: str = ""
    findings: int = 0
    # How doctor read the result: "json", "junit", "text", or "output" when it could not.
    read_as: str = ""
    # False when the project does not use the tool (not configured, no tests): its absence
    # leaves nothing unchecked that the project asked for.
    applies: bool = True
    # True when the caller left the tool out (--quick skips the tests). Not in the payload:
    # its reason says so. A tool that applies and could not run fails doctor; this one does not.
    left_out: bool = False
    # Where a suite ran, from the repository root, when not at the root (a web app in `web/`).
    working_directory: str = ""
    # A check that can fail the project but never proves it healthy (the secrets scan finds
    # committed credentials; finding none says nothing about the code). Not in the payload.
    guard: bool = False
    # The variables the project's own test script exports, and that script; for a Rust suite,
    # the RUSTFLAGS of the CI's test job, and the CI file.
    env: dict[str, str] = field(default_factory=dict)
    env_from: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "tool": self.tool,
            "status": self.status,
            "command": self.command,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "findings": self.findings,
            "applies": self.applies,
        }
        for key in (
            "more_commands",
            "reason",
            "next_command",
            "summary",
            "read_as",
            "working_directory",
            "env_from",
            "env",
        ):
            value = getattr(self, key)
            if value:
                out[key] = value
        return out


@dataclass
class ToolReport:
    runs: list[ToolRun] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


Progress = Callable[[str, ToolRun | None], None]


@dataclass(frozen=True)
class _Result:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    error: str = ""

    @property
    def output(self) -> str:
        return f"{self.stdout}\n{self.stderr}"


def tools_disabled() -> bool:
    return os.environ.get(NO_TOOLS_ENV, "") not in ("", "0")


def _run(
    cmd: Sequence[str], root: Path, timeout: int | None, extra_env: dict[str, str] | None = None
) -> _Result:
    env = {**os.environ, **(extra_env or {})}
    env[NO_TOOLS_ENV] = "1"
    if pytest_subtests.PLUGIN in cmd:
        env["PYTHONPATH"] = pytest_subtests.plugin_path(env.get("PYTHONPATH", ""))
    started = time.monotonic()
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _Result(None, "", "", int((time.monotonic() - started) * 1000), timed_out=True)
    except OSError as exc:
        return _Result(None, "", "", 0, error=str(exc))
    return _Result(
        proc.returncode,
        proc.stdout or "",
        proc.stderr or "",
        int((time.monotonic() - started) * 1000),
    )


@lru_cache(maxsize=1)
def _python_on_path() -> str:
    return shutil.which("python") or ""


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(path))


def _display(cmd: Sequence[str], root: Path) -> list[str]:
    """The command as a person would type it in the project: an interpreter inside the project
    is shown relative to it, and the `python` on PATH as `python`."""

    shown = list(cmd)
    if not shown or not Path(shown[0]).is_absolute():
        return shown
    exe = Path(shown[0])
    # A venv's python is a link to the interpreter that made it: never follow it, or the
    # command names that interpreter (or `python`) and runs outside the project's environment.
    for base in dict.fromkeys((Path(os.path.abspath(root)), _resolved(root))):
        try:
            shown[0] = Path(os.path.abspath(exe)).relative_to(base).as_posix()
            return shown
        except ValueError:
            continue
    try:
        shown[0] = exe.resolve().relative_to(_resolved(root)).as_posix()
        return shown
    except (OSError, ValueError):
        # Not inside the project (or not resolvable): try the PATH python next.
        pass
    on_path = _python_on_path()
    try:
        if on_path and os.path.samefile(on_path, exe):
            shown[0] = "python"
    except OSError:
        # One of the two files cannot be read: keep the full path, which is still correct.
        pass
    return shown


def _tail(output: str) -> tuple[str, ...]:
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    return tuple(lines[-_OUTPUT_TAIL_LINES:])


def _tool_error(tool: str, command: Sequence[str], result: _Result) -> Finding:
    return Finding(
        id=f"{tool.replace(' ', '-')}:exit-{result.exit_code}",
        tool=tool.split()[0],
        kind="tool_error",
        severity="high",
        message=f"{tool} exited with code {result.exit_code} and reported nothing doctor could read",
        output=_tail(result.output),
        fix=f"run the command and fix what {tool} reports",
        verify=tuple(command),
    )


def _not_run(
    tool: str, reason: str, command: Sequence[str] = (), next_command: str = ""
) -> ToolRun:
    return ToolRun(
        tool=tool, status=NOT_RUN, command=list(command), reason=reason, next_command=next_command
    )


def _skipped(tool: str, reason: str) -> ToolRun:
    """The project does not use this tool."""

    run = _not_run(tool, reason)
    run.applies = False
    return run


def _unrunnable(
    tool: str,
    executable: str,
    env: ProjectPython,
    shown: list[str],
    result: _Result,
    setup: str,
    timeout: int | None,
    root: Path,
) -> ToolRun | None:
    """The run that says why the tool did not check anything, or None when it did.

    A tool that is not installed names the command that installs it where the project gets it
    from (`missing_tool_setup`): the project's own setup does not always install it.
    """

    if result.timed_out:
        return _not_run(tool, f"stopped after {timeout} seconds (--timeout)", shown)
    if result.error:
        return _not_run(tool, f"could not start: {result.error}", shown, setup)
    name = tool.split()[0]
    if missing_tool_problem(result.output, name, executable, env) is None:
        return None
    install = missing_tool_setup(root, name, env)
    problem = missing_tool_problem(result.output, name, executable, env, install)
    return _not_run(tool, str(problem), shown, f"{install} && {RERUN}")


def _fixture_keys_summary(counted: int, fixtures: Sequence[str]) -> str:
    """The secrets scan's detail when it left test fixture keys out of its count: the files that
    hold them, three named and the rest counted."""

    from .gates.security_gate import fixture_keys_note

    head = f"{counted} finding{'' if counted == 1 else 's'}" if counted else "no findings"
    return f"{head}; {fixture_keys_note(fixtures)}"


def _finish(run: ToolRun, result: _Result, found: list[Finding]) -> ToolRun:
    run.exit_code = result.exit_code
    run.duration_ms = result.duration_ms
    run.findings = len(found)
    run.status = FAILED if found else PASSED
    return run


class _Runner:
    def __init__(self, root: Path, *, timeout: int | None, progress: Progress | None) -> None:
        self.root = root
        self.timeout = timeout
        self.progress = progress
        self.report = ToolReport()

    def start(self, tool: str) -> None:
        if self.progress:
            self.progress(tool, None)

    def add(self, run: ToolRun, found: Sequence[Finding] = ()) -> None:
        self.report.runs.append(run)
        self.report.findings.extend(found)
        if self.progress:
            self.progress(run.tool, run)

    def run_command(self, cmd: Sequence[str], env: dict[str, str] | None = None) -> _Result:
        if env:
            return _run(cmd, self.root, self.timeout, env)
        return _run(cmd, self.root, self.timeout)

    # secrets ------------------------------------------------------------------------------
    def secrets(self) -> None:
        """Credentials committed to the repository: AWS keys, tokens, private keys."""

        from .gates.security_gate import SecurityScanError, scan_repo

        shown = ["python", "-m", "sdetkit", "security", "scan", "--secrets-only"]
        self.start("secrets scan")
        started = time.monotonic()
        try:
            hits = scan_repo(self.root, secrets_only=True)
        except (OSError, SecurityScanError) as exc:
            unread = _not_run(
                "secrets scan", f"the secrets scan could not read the repository: {exc}"
            )
            unread.guard = True
            self.add(unread)
            return
        found = [
            Finding(
                id=f"secrets:{hit.path}:{hit.line}",
                tool="secrets scan",
                kind="security",
                severity="high",
                message=f"{hit.message} committed to the repository",
                file=hit.path,
                line=hit.line,
                code=hit.rule_id,
                source_line="",
                fix="remove the credential from the repository and rotate it",
                verify=tuple(shown),
            )
            for hit in hits
            if hit.severity != "info"
        ]
        run = ToolRun("secrets scan", PASSED, shown, read_as="json", guard=True)
        run.exit_code = 1 if found else 0
        run.duration_ms = int((time.monotonic() - started) * 1000)
        run.findings = len(found)
        run.status = FAILED if found else PASSED
        # A private key under a test directory is a test fixture (info level): named, not counted.
        fixtures = sorted({hit.path for hit in hits if hit.severity == "info"})
        if fixtures:
            run.summary = _fixture_keys_summary(len(found), fixtures)
        self.add(run, found)

    # ruff check ---------------------------------------------------------------------------
    def ruff(self, env: ProjectPython, config: GateConfig, setup: str) -> None:
        plan = plan_ruff(self.root, config, command="check")
        if plan.skipped:
            self.add(_skipped("ruff", plan.skip_reason))
            return
        ruff = env.runner("ruff")
        cmd = [*ruff, "check", "--output-format", "json", "--no-fix", *plan.args]
        shown = _display(cmd, self.root)
        self.start("ruff")
        result = self.run_command(cmd)
        unrunnable = _unrunnable("ruff", cmd[0], env, shown, result, setup, self.timeout, self.root)
        if unrunnable:
            self.add(unrunnable)
            return
        found = read_ruff(result.stdout, self.root, ruff=_display(ruff, self.root))
        run = ToolRun("ruff", PASSED, shown, read_as="json")
        if (
            found is None
            or (result.exit_code not in (0, 1))
            or (result.exit_code == 1 and not found)
        ):
            if result.exit_code == 0:
                self.add(_finish(run, result, []))
                return
            run.read_as = "output"
            found = [_tool_error("ruff", shown, result)]
        self.add(_finish(run, result, found), found)

    # ruff format --check ------------------------------------------------------------------
    def ruff_format(self, env: ProjectPython, config: GateConfig, setup: str) -> None:
        plan = plan_ruff(self.root, config, command="format")
        if plan.skipped:
            self.add(_skipped("ruff format", plan.skip_reason))
            return
        ruff = env.runner("ruff")
        # The JSON names each file and where it first differs. Without the flag ruff 0.16 and
        # later print a diff (or whatever `output-format` the project configures).
        cmd = [*ruff, "format", "--check", "--output-format", "json", *plan.args]
        self.start("ruff format")
        result = self.run_command(cmd)
        if (
            result.exit_code == 2
            and "unexpected argument" in result.output
            and "--output-format" in result.output
        ):
            # ruff 0.12 and older have no formatter output formats: read `Would reformat:`.
            # (0.13 to 0.15 take the flag but print those lines unless preview is on.)
            cmd = [*ruff, "format", "--check", *plan.args]
            result = self.run_command(cmd)
        shown = _display(cmd, self.root)
        unrunnable = _unrunnable(
            "ruff format", cmd[0], env, shown, result, setup, self.timeout, self.root
        )
        if unrunnable:
            self.add(unrunnable)
            return
        found = read_ruff_format(result.output, self.root, ruff=_display(ruff, self.root))
        read_as = "json" if ruff_format_json(result.output) is not None else "text"
        run = ToolRun("ruff format", PASSED, shown, read_as=read_as)
        syntax_reported = any(item.code == "syntax-error" for item in self.report.findings)
        if result.exit_code not in (0, 1) and not syntax_reported:
            # A file ruff check found unparsable makes format fail too; that is one problem.
            run.read_as = "output"
            found = [*found, _tool_error("ruff format", shown, result)]
        elif result.exit_code == 1 and not found:
            run.read_as = "output"
            found = [_tool_error("ruff format", shown, result)]
        self.add(_finish(run, result, found), found)

    # mypy ---------------------------------------------------------------------------------
    def mypy(self, env: ProjectPython, config: GateConfig, setup: str) -> None:
        plan = plan_mypy(self.root, config, None)
        if plan.skipped:
            self.add(_skipped("mypy", plan.skip_reason))
            return
        prefix = _display(mypy_command(env, ()), self.root)
        self.start("mypy")
        commands: list[list[str]] = []
        found: list[Finding] = []
        seen: set[str] = set()
        total_ms = 0
        last: _Result | None = None
        read_as = "json"
        for args in (plan.args, *plan.more):
            cmd = [*mypy_command(env, args), "-O", "json"]
            result = self.run_command(cmd)
            if result.exit_code == 2 and "-O" in result.output and "unrecognized" in result.output:
                # mypy before 1.11 has no JSON output: read its one-line messages instead.
                cmd = [*mypy_command(env, args), *_MYPY_TEXT_FLAGS]
                result = self.run_command(cmd)
                read_as = "text"
            shown = _display(cmd, self.root)
            commands.append(shown)
            total_ms += result.duration_ms
            last = result
            unrunnable = _unrunnable(
                "mypy", cmd[0], env, shown, result, setup, self.timeout, self.root
            )
            if unrunnable is None and env.is_sdetkit:
                problem = mypy_environment_problem(result.output, self.root)
                if problem:
                    unrunnable = _not_run("mypy", problem, shown, setup)
            if unrunnable:
                self.add(unrunnable)
                return
            records = read_mypy(result.output, self.root, mypy=prefix)
            if result.exit_code != 0 and not records:
                read_as = "output"
                records = [_tool_error("mypy", shown, result)]
            for item in records or []:
                if item.id not in seen:
                    seen.add(item.id)
                    found.append(item)
        assert last is not None
        run = ToolRun("mypy", PASSED, commands[0], more_commands=commands[1:], read_as=read_as)
        run = _finish(run, last, found)
        run.duration_ms = total_ms
        self.add(run, found)

    # pytest -------------------------------------------------------------------------------
    def pytest(
        self,
        env: ProjectPython,
        config: GateConfig,
        setup: str,
        *,
        quick: bool,
        workspace: bool = False,
        plan: StepPlan | None = None,
    ) -> None:
        if plan is None:
            model = build_repo_model(self.root)
            plan = plan_pytest(self.root, config, None, False, model=model)
            workspace = model.needs_suite_isolation()
        if plan.skipped:
            self.add(_skipped("pytest", plan.skip_reason))
            return
        if quick:
            skipped = _not_run("pytest", "--quick skips the tests")
            skipped.left_out = True
            self.add(skipped)
            return
        python = [env.executable]
        if "pytest" not in env.tools and not env.is_sdetkit:
            install = missing_tool_setup(self.root, "pytest", env)
            self.add(
                _not_run(
                    "pytest",
                    uninstalled_tool_problem("pytest", env, install),
                    _display([*python, "-m", "pytest", *plan.args], self.root),
                    f"{install} && {RERUN}",
                )
            )
            return
        with tempfile.TemporaryDirectory(prefix="sdetkit-doctor-") as temp_dir:
            junit = Path(temp_dir) / "junit.xml"
            args = list(plan.args)
            test_env, test_env_from = project_test_env(self.root)

            def command(args: list[str]) -> list[str]:
                return [
                    *python,
                    "-m",
                    "pytest",
                    "-p",
                    pytest_subtests.PLUGIN,
                    f"--junitxml={junit}",
                    "-o",
                    "junit_family=xunit1",
                    "--tb=short",
                    *args,
                ]

            self.start("pytest")
            result = self.run_command(command(args), test_env)
            rerun = rerun_past_collection_errors(args, result.output)
            if rerun is not None:
                # A loading error stopped every test: run the rest, so a failure is not hidden.
                args = rerun
                junit.unlink(missing_ok=True)
                result = self.run_command(command(args), test_env)
            shown = _display([*python, "-m", "pytest", *args], self.root)
            unrunnable = _unrunnable(
                "pytest", env.executable, env, shown, result, setup, self.timeout, self.root
            )
            if unrunnable:
                self.add(unrunnable)
                return
            report = read_junit(junit, self.root, python=_display(python, self.root))
        run = ToolRun(
            "pytest", PASSED, shown, read_as="junit", env=test_env, env_from=test_env_from
        )
        if result.exit_code == 5 and not (report and report.findings):
            unchecked = _not_run("pytest", "pytest collected no tests", shown)
            unchecked.exit_code, unchecked.duration_ms = result.exit_code, result.duration_ms
            self.add(unchecked)
            return
        if result.exit_code == 0 and (
            not report or not (report.counts["passed"] or report.counts["failed"])
        ):
            why = (
                "pytest skipped every test"
                if report
                else "pytest did not produce a complete, readable JUnit report"
            )
            unchecked = _not_run("pytest", why, shown)
            unchecked.exit_code, unchecked.duration_ms = result.exit_code, result.duration_ms
            self.add(unchecked)
            return
        found = report.findings if report else []
        if report:
            counts = report.counts
            run.summary = ", ".join(
                f"{counts[key]} {key}" for key in ("failed", "passed", "skipped") if counts.get(key)
            )
        if result.exit_code != 0:
            problem = self._pytest_environment(result, env, found)
            tagless = None if problem else tagless_clone_problem(result.output, self.root, env)
            if tagless:
                # The tests failed on the version a clone without tags gave the project: fetch
                # the tags, then build the project again so its version is computed from them.
                problem = tagless[0]
                setup = f"{tagless[1]} && {reinstall_project_command(self.root)} && {RERUN}"
            if problem:
                unchecked = _not_run("pytest", problem, shown, setup)
                unchecked.exit_code, unchecked.duration_ms = result.exit_code, result.duration_ms
                self.add(unchecked)
                return
            if not found:
                run.read_as = "output"
                found = [_tool_error("pytest", shown, result)]
        if workspace and not found and report and report.counts["skipped"]:
            found = [
                Finding(
                    id="pytest:skips",
                    tool="pytest",
                    kind="test",
                    severity="medium",
                    message="pytest reported skipped workspace tests",
                    output=(run.summary,),
                    fix="Review the skipped cases and run the affected tests.",
                    verify=tuple(shown),
                )
            ]
            run = _finish(run, result, found)
            run.status = REVIEW
            self.add(run, found)
            return
        self.add(_finish(run, result, found), found)

    # every other suite ----------------------------------------------------------------------
    def suites(
        self, model: RepoModel, *, quick: bool, project: ProjectPython | None = None
    ) -> None:
        """Each JavaScript/TypeScript, Go, Rust (and other) suite the repository model names, run
        as `gate fast` runs it: its configure, build and test commands in its own folder,
        stopping at the first that fails."""

        if gap := unresolved_ctest(model):
            self.add(
                _not_run(
                    "tests:cpp:selection",
                    gap,
                    next_command=f"Resolve the CTest directory and test selection, then run {RERUN}",
                )
            )
        for suite in model.nested_python_suites():
            if quick:
                skipped = _not_run(suite.step_id, "--quick skips the tests")
                skipped.left_out = True
                skipped.working_directory = suite.working_directory
                self.add(skipped)
                continue
            self.start(suite.step_id)
            self.add(*run_workspace_pytest(self.root, suite, timeout=self.timeout, project=project))
        for suite in model.non_python_suites():
            tool = suite.step_id
            shown = suite.argv()[-1] if suite.commands else []
            where = "" if suite.working_directory == "." else suite.working_directory
            if quick:
                skipped = _not_run(tool, "--quick skips the tests")
                skipped.left_out = True
                self.add(skipped)
                continue
            plan = plan_suite(self.root, suite)
            if plan.skipped:
                exe = plan.skip_reason.removesuffix(" is not installed")
                hint = (
                    f"install {exe}, then: python -m sdetkit doctor"
                    if exe != plan.skip_reason
                    else ""
                )
                self.add(_not_run(tool, plan.skip_reason, shown, hint))
                continue
            setup = suite_setup_problem(self.root, suite)
            if setup is not None:
                self.add(_not_run(tool, setup.reason, shown, setup.next_command))
                continue
            self.start(tool)
            ran: list[list[str]] = []
            total_ms = 0
            result = _Result(0, "", "", 0)
            order = GoOrder.for_suite(suite, self.root, RERUN)
            evidence = suite_evidence(suite, RERUN, root=self.root)
            with suite_workspace(self.root, suite, order) as workspace:
                if workspace is None:
                    self.add(_not_run(tool, STALE_CTEST, shown, RERUN))
                    continue
                folder, commands = workspace
                for argv in commands:
                    # `npm` is `npm.cmd` on Windows, which only a lookup on PATH finds.
                    exe = argv[0] if "/" in argv[0] else (shutil.which(argv[0]) or argv[0])
                    # A Rust suite runs with the CI's RUSTFLAGS: a warning the CI denies fails here.
                    result = (
                        _run([exe, *argv[1:]], folder, self.timeout, suite.environment)
                        if suite.env
                        else _run([exe, *argv[1:]], folder, self.timeout)
                    )
                    ran.append(argv)
                    total_ms += result.duration_ms
                    if order:
                        text = order.read(result.stdout, result.stderr, result.exit_code)
                        result = replace(result, stdout=text)
                    if result.exit_code != 0 or (order and (order.problem or order.failed)):
                        break
                    if not evidence.read(argv, result.stdout, result.stderr):
                        break
            failed = ran[-1] if ran else shown
            unchecked = None
            if result.timed_out:
                unchecked = _not_run(
                    tool, f"stopped after {self.timeout} seconds (--timeout)", failed
                )
            elif result.error:
                unchecked = _not_run(tool, f"could not start: {result.error}", failed)
            elif evidence.problem and result.exit_code == 0:
                unchecked = _not_run(
                    tool, evidence.problem.reason, failed, evidence.problem.next_command
                )
            elif order and order.problem:
                unchecked = _not_run(tool, order.problem.reason, failed, order.problem.next_command)
            elif result.exit_code != 0 and not (order and order.findings):
                problem = suite_environment_problem(
                    result.output, suite, result.exit_code, self.root
                )
                if problem is not None:
                    unchecked = _not_run(tool, problem.reason, failed, problem.next_command)
            if unchecked is not None:
                if order is not None or evidence.problem:
                    unchecked.command, unchecked.more_commands = ran[0], ran[1:]
                unchecked.exit_code, unchecked.duration_ms = result.exit_code, total_ms
                unchecked.working_directory = where
                unchecked.env, unchecked.env_from = suite.environment, suite.env_from
                self.add(unchecked)
                continue
            read = (
                SuiteResult(findings=order.findings)
                if order and order.findings
                else read_suite_output(
                    result.output,
                    suite=suite,
                    root=self.root,
                    exit_code=result.exit_code,
                    reported_failure=bool(order and order.failed),
                    command=failed,
                )
            )
            if evidence.finding and result.exit_code == 0:
                read = SuiteResult(findings=[evidence.finding])
            if folder != self.root / suite.working_directory:
                # Running just CTest would replay the stale tree instead of rebuilding.
                read = replace(
                    read, findings=[replace(f, verify=tuple(RERUN.split())) for f in read.findings]
                )
            run = ToolRun(
                tool,
                PASSED,
                ran[0] if ran else shown,
                more_commands=ran[1:],
                summary=read.summary,
                read_as="json" if order else "output" if read.unreadable else "text",
                working_directory=where,
                env=suite.environment,
                env_from=suite.env_from,
            )
            run = _finish(run, result, read.findings)
            if evidence.finding and evidence.finding.severity == "medium" and result.exit_code == 0:
                run.status = REVIEW
            if evidence.problem:
                run.summary = evidence.problem.reason
            run.duration_ms = total_ms
            self.add(run, read.findings)

    def _pytest_environment(
        self, result: _Result, env: ProjectPython, found: Sequence[Finding]
    ) -> str | None:
        """Why this failing run says nothing about the code, or None when its failures count."""

        checkout = checkout_problem(self.root, env)
        if checkout is not None and checkout.installed:
            # The tests imported another copy of the project: their results are about that copy.
            return checkout.reason
        problem = pytest_environment_problem(result.output, self.root, env)
        imports_only = all(
            item.code in {"ModuleNotFoundError", "ImportError", "collection error"}
            for item in found
        )
        if problem and imports_only:
            return problem
        if not found and checkout is not None:
            return checkout.reason
        return None


def run_workspace_pytest(
    root: Path,
    suite: TestSuite,
    *,
    timeout: int | None = None,
    project: ProjectPython | None = None,
    full: bool = False,
    plan: StepPlan | None = None,
) -> tuple[ToolRun, list[Finding]]:
    """Share Doctor's isolated JUnit run with Gate, keeping paths relative to the repository."""
    where = suite.working_directory
    rerun = ("python", "-m", "sdetkit", "gate", "fast", f"--root={where}", "--only", "pytest")
    try:
        folder = safe_path(root, where)
        if folder != root.resolve() / where or not folder.is_dir():
            raise ValueError(f"missing or redirected workspace {where}")
        config = load_gate_config(folder)
        if config.errors:
            raise ValueError("; ".join(config.errors))
        if project is not None and (where == "." or project.source == "--python"):
            env = project
        else:
            env = resolve_project_python(folder, None)
            if project and (env.is_sdetkit or env.source in ("VIRTUAL_ENV", "PATH")):
                env = project
    except (OSError, ValueError, RuntimeError) as exc:
        skipped = _not_run(
            suite.step_id,
            str(exc),
            next_command="Restore the workspace directory and configuration, then: python -m sdetkit gate fast --only pytest",
        )
        skipped.working_directory = where
        return skipped, []
    runner = _Runner(folder, timeout=timeout, progress=None)
    if plan is None:
        # The model identified this suite, so even an empty workspace needs
        # an execution result. Never silently skip its pytest command.
        plan = plan_pytest(folder, config, None, full, force=True, model=build_repo_model(folder))
    runner.pytest(env, config, setup_command(folder), quick=False, workspace=True, plan=plan)
    [run] = runner.report.runs
    if where != ".":
        run.tool = suite.step_id
        run.working_directory = where
    if run.status == NOT_RUN:
        install = run.next_command.removesuffix(f" && {RERUN}")
        run.next_command = (
            f"(cd {shlex.quote(where)} && {install}) && {RERUN}" if install else shlex.join(rerun)
        )
    if where == ".":
        return run, runner.report.findings
    findings = [
        replace(
            item,
            id=f"{suite.step_id}:{item.id}",
            file=f"{where}/{item.file}" if item.file else "",
            called=tuple(replace(call, file=f"{where}/{call.file}") for call in item.called),
            verify=rerun,
        )
        for item in runner.report.findings
    ]
    return run, findings


def run_tools(
    root: Path,
    *,
    quick: bool = False,
    timeout: int | None = None,
    progress: Progress | None = None,
) -> ToolReport:
    """Run ruff, ruff format, mypy and pytest on the project at `root`, cheapest first, then
    every other test suite the repository has, then look for committed credentials."""

    clear_caches()
    runner = _Runner(root, timeout=timeout, progress=progress)
    tools = ("ruff", "ruff format", "mypy", "pytest")
    config = load_gate_config(root)
    if config.errors:
        for tool in tools:
            runner.add(_not_run(tool, "; ".join(config.errors)))
        return runner.report
    env = None
    try:
        env = resolve_project_python(root, None)
    except ValueError as exc:
        for tool in tools:
            runner.add(_not_run(tool, str(exc)))
    else:
        setup = f"{setup_command(root)} && {RERUN}"
        runner.ruff(env, config, setup)
        runner.ruff_format(env, config, setup)
        runner.mypy(env, config, setup)
        runner.pytest(env, config, setup, quick=quick)
    runner.suites(build_repo_model(root), quick=quick, project=env)
    runner.secrets()
    runner.report.findings = sort_findings(runner.report.findings)
    return runner.report
