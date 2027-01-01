"""Build the project before running CTest. Verify the actual order, even with exit code 0."""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

import pytest

from sdetkit import doctor, doctor_tools, lanes
from sdetkit.front_door import flakiness, shuffled
from sdetkit.gates import gate, gate_config
from sdetkit.repo_model import build_repo_model
from sdetkit.suite_readers import suite_environment_problem


def _project(tmp_path: Path, *commands: str) -> Path:
    root = tmp_path / "project"
    ci = root / ".github/workflows/ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text(
        "jobs:\n  test:\n    steps:\n" + "".join(f"      - run: {cmd}\n" for cmd in commands),
        encoding="utf-8",
    )
    (root / "CMakeLists.txt").write_text("project(test)\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "configure", ["cmake -B build -DTESTS=ON -S .", "cmake -G Ninja -S . -B build"]
)
def test_configuration_can_start_with_generator_or_build_dir(
    tmp_path: Path, configure: str
) -> None:
    commands = (configure, "cmake --build build", "ctest --test-dir build")
    root = _project(tmp_path, *commands)
    assert build_repo_model(root).test_suites[0].commands == commands


@pytest.mark.parametrize(
    "configure",
    [
        "cmake -G Ninja -S . -B ../outside",
        "cmake -B build -S ../other",
        "cmake -G Ninja -S . -B ${{matrix.dir}}",
        "cmake -B build -S",
        "cmake -E echo -S . -B build",
    ],
)
def test_do_not_guess_dynamic_or_unscoped_configuration(tmp_path: Path, configure: str) -> None:
    root = _project(tmp_path, configure, "ctest")
    assert build_repo_model(root).test_suites[0].commands == ("ctest --test-dir .",)


@pytest.mark.parametrize("helper", ["conanfile.py", "setversion.py"])
def test_native_test_directory_and_python_tool_do_not_imply_pytest(
    tmp_path: Path, helper: str
) -> None:
    root = _project(tmp_path, "ctest")
    (root / helper).write_text("# maintenance\n", encoding="utf-8")
    (root / "test").mkdir()
    (root / "test/CMakeLists.txt").touch()
    model = build_repo_model(root)
    config = gate_config.GateConfig()
    assert model.has_python
    assert gate_config.plan_pytest(root, config, None, False, model=model).skipped
    assert not gate_config.plan_pytest(root, config, None, False, model=model, force=True).skipped
    assert not gate_config.plan_pytest(root, config, "-x", False, model=model).skipped


@pytest.mark.parametrize(
    "path",
    [
        "test/units/check.py",
        "python/test_bad.py",
        "conftest.py",
        "core_test.py",
        ".pytest.ini",
        "test_py.py",
    ],
)
def test_native_tests_do_not_hide_python_tests(tmp_path: Path, path: str) -> None:
    root = _project(tmp_path, "ctest")
    (root / "helper.py").touch()
    (root / "test").mkdir()
    (root / "test/native.cpp").touch()
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).touch()
    assert not gate_config.plan_pytest(
        root, gate_config.GateConfig(), None, False, model=build_repo_model(root)
    ).skipped


@pytest.mark.parametrize(
    "error",
    [
        "Error: could not load cache",
        "Error: not a CMake build directory (missing CMakeCache.txt)",
        "Error: {root}/build is not a directory",
    ],
)
def test_missing_configuration_is_not_a_compiler_failure(tmp_path: Path, error: str) -> None:
    root = _project(tmp_path, "cmake --build build", "ctest --test-dir build")
    suite = build_repo_model(root).test_suites[0]
    text = error.format(root=root.as_posix())
    assert suite_environment_problem(text, suite, 1, root)
    assert not suite_environment_problem("compiler error\n" + text, suite, 1, root)


def test_missing_ctest_seed_support_blocks_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, "ctest --test-dir build")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, stdout="--schedule-random"),
    )
    record = flakiness.run(build_repo_model(root), lanes.LaneContext(root, tmp_path / "results"))
    assert record["status"] == "not_run"
    assert "4.1" in record["not_run_reason"]


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (FileNotFoundError("private/tool-path"), "could not start"),
        (subprocess.CalledProcessError(6, "ctest"), "exited with code 6"),
        (subprocess.TimeoutExpired("ctest", 30), "timed out"),
        (UnicodeError("bad bytes"), "could not read"),
    ],
)
def test_ctest_help_failure_is_distinct_from_an_old_toolchain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, detail: str
) -> None:
    root = _project(tmp_path, "ctest --test-dir build")
    model = build_repo_model(root)

    def failed_probe(command: list[str], **kwargs: object) -> None:
        assert command == ["ctest", "--help"]
        raise error

    monkeypatch.setattr(subprocess, "run", failed_probe)
    record = flakiness.run(model, lanes.LaneContext(root, tmp_path / "results"))
    assert record["status"] == "not_run"
    reason = record["not_run_reason"]
    assert "ctest --help" in reason and detail in reason.lower()
    assert "private/tool-path" not in reason and "4.1" not in reason
    assert "ctest --version" in record["setup_command"]


def _compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, *commands: str
) -> dict:
    commands = commands or ("ctest --test-dir build -C Release -VV",)
    folders = ["first", "second"] if scenario == "second" else ["build"]
    setup = [f"cmake -B {folder} -DCMAKE_BUILD_TYPE=Release -S ." for folder in folders]
    setup.extend(f"cmake --build {folder} --config Release" for folder in folders)
    root = _project(tmp_path, *setup, *commands)
    evidence = tmp_path / "evidence"
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if argv == ["ctest", "--help"]:
            return subprocess.CompletedProcess(argv, 0, stdout="--schedule-random-seed")
        calls.append(argv)
        workspace = kwargs["cwd"]
        assert isinstance(workspace, Path) and workspace.is_relative_to(evidence)
        assert workspace != root
        if len(calls) == 1:
            assert not any(workspace.iterdir())
        if argv[0] == "cmake":
            if scenario == "build-timeout" and "--build" in argv:
                raise subprocess.TimeoutExpired(argv, 1)
            if scenario == "no-cmake":
                raise FileNotFoundError("cmake")
            rc = int(
                scenario == "configure-error" or (scenario == "build-error" and "--build" in argv)
            )
            return subprocess.CompletedProcess(argv, rc, stdout="", stderr="")
        assert "-j1" in argv
        seed = (
            argv[argv.index("--schedule-random-seed") + 1]
            if "--schedule-random-seed" in argv
            else ""
        )
        path = Path(argv[argv.index("--output-junit") + 1])
        assert path.is_relative_to(evidence)
        assert not path.exists()
        if scenario == "delayed-timeout" and seed == str(shuffled.SEEDS[-1]):
            raise subprocess.TimeoutExpired(argv, 1)
        if scenario == "early-success" and seed == str(shuffled.SEEDS[-1]):
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if scenario == "timeout" and seed:
            raise subprocess.TimeoutExpired(argv, 1)
        if scenario == "missing" and seed:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        names = ["alpha", "beta"]
        if scenario == "changed" and seed:
            names.append("gamma")
        if scenario == "single":
            names = ["only"]
        if scenario == "empty":
            names = []
        reorder = (
            seed
            and scenario != "same"
            and (scenario != "delayed" or seed == str(shuffled.SEEDS[-1]))
        )
        ordered = names[::-1] if reorder else names
        if scenario == "wrong-name" and seed:
            ordered = ["alpha", "gamma"]
        failed = (
            scenario == "always"
            or (scenario == "intermittent" and seed == "2026")
            or (scenario == "second" and "second" in argv)
        )
        skipped = scenario == "skip" or (scenario == "late-skip" and bool(seed))
        xml = (
            "<testsuite>"
            + "".join(
                f'<testcase name="{name}" classname="{name}">'
                + ("<failure/>" if i == 0 and failed else "<skipped/>" if skipped else "")
                + "</testcase>"
                for i, name in enumerate(names)
            )
            + "</testsuite>"
        )
        if scenario == "broken":
            xml = "<testsuite>"
        if scenario == "duplicate":
            xml = xml.replace("beta", "alpha")
        if scenario == "teardown":
            xml = '<testsuite><testcase name="x"><failure/></testcase><testcase name="x"><error message="failed on teardown"/></testcase></testsuite>'
        if scenario == "xml-failure":
            xml = xml.replace("</testcase>", "<failure/></testcase>")
        path.write_text(xml, encoding="utf-8")
        if scenario == "stdout-failure":
            failed = True
        code = 8 if failed or scenario == "process" else 0
        if scenario == "stdout-failure":
            code = 0
        output = "".join(f"    Start {i}: {name}\n" for i, name in enumerate(ordered, 1))
        for i, name in enumerate(ordered, 1):
            state = (
                "***Failed"
                if failed and name == names[0]
                else "***Skipped"
                if skipped
                else "Passed"
            )
            output += f"{i}/{len(names)} Test #{i}: {name} ... {state} 0.01 sec\n"
        output += f"{50 if failed else 100}% tests passed, {int(failed)} tests failed out of {len(names)}\n"
        return subprocess.CompletedProcess(argv, code, stdout=output, stderr="")

    model = build_repo_model(root)
    monkeypatch.setattr(subprocess, "run", run)
    record = flakiness.run(model, lanes.LaneContext(root, evidence))
    assert not lanes.validate_lane(record, project_root=root)
    if scenario != "no-cmake":
        assert [run["command"] for run in record["tool_runs"]] == calls
    if calls:
        expected = [shlex.split(cmd) for cmd in setup[: len(calls)]]
        for step in expected:
            if "-S" in step:
                step[step.index("-S") + 1] = str(root)
        assert calls[: len(setup)] == expected
    return record


@pytest.mark.parametrize(
    ("scenario", "exit_codes"),
    [
        ("configure-error", [1]),
        ("build-error", [0, 1]),
        ("build-timeout", [0, None]),
        ("no-cmake", []),
    ],
)
def test_build_must_finish_before_any_order_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, exit_codes: list[int | None]
) -> None:
    record = _compare(tmp_path, monkeypatch, scenario)
    assert record["status"] == "not_run"
    assert "CMake" in record["not_run_reason"]
    assert [run["rc"] for run in record["tool_runs"]] == exit_codes


@pytest.mark.parametrize(
    "setup",
    [
        (),
        ("cmake --build build",),
        ("cmake -S . -B build",),
        ("cmake -S . -B other", "cmake --build other"),
        ("cmake -S . -B build", "cmake --build build --config Debug"),
        ("cmake -S . -B build", "cmake --build build --target install"),
        ("cmake -S . -B build", "cmake --build build", "cmake --install build"),
        ("cmake -S . -B build", "cmake --build build", "cmake --build ../outside"),
        ("cmake -S ../other -B build", "cmake --build build"),
        (
            "cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE=../host.cmake",
            "cmake --build build --config Release",
        ),
    ],
)
def test_unverified_build_cannot_supply_ctest_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: tuple[str, ...]
) -> None:
    root = _project(tmp_path, *setup, "ctest --test-dir build -C Release")
    model = build_repo_model(root)

    def only_help(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert argv == ["ctest", "--help"]
        return subprocess.CompletedProcess(argv, 0, stdout="--schedule-random-seed")

    monkeypatch.setattr(subprocess, "run", only_help)
    record = flakiness.run(model, lanes.LaneContext(root, tmp_path / "results"))
    assert record["status"] == "not_run"
    assert not record["tool_runs"]


def test_ctest_uses_observed_start_order_not_junit_file_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _compare(tmp_path, monkeypatch, "good")
    assert record["status"] == "passed"
    commands = [run["command"] for run in record["tool_runs"][2:]]
    assert len(commands) == len(shuffled.SEEDS) + 1
    assert all(
        cmd[:6] == ["ctest", "--test-dir", "build", "-C", "Release", "-VV"] for cmd in commands
    )
    assert all(Path(cmd[-1]).is_file() for cmd in commands)
    assert "--schedule-random" not in commands[0]
    assert [cmd[cmd.index("--schedule-random-seed") + 1] for cmd in commands[1:]] == list(
        map(str, shuffled.SEEDS)
    )


@pytest.mark.parametrize(
    ("scenario", "status"),
    [
        ("always", "failed"),
        ("delayed", "passed"),
        ("delayed-timeout", "review"),
        ("early-success", "not_run"),
        ("broken", "not_run"),
        ("duplicate", "not_run"),
        ("teardown", "failed"),
        ("stdout-failure", "failed"),
        ("xml-failure", "failed"),
        ("intermittent", "review"),
        ("same", "not_run"),
        ("missing", "not_run"),
        ("wrong-name", "not_run"),
        ("changed", "not_run"),
        ("skip", "not_run"),
        ("late-skip", "not_run"),
        ("empty", "not_run"),
        ("single", "not_run"),
        ("timeout", "review"),
        ("process", "not_run"),
    ],
)
def test_ctest_order_requires_complete_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, status: str
) -> None:
    record = _compare(tmp_path, monkeypatch, scenario)
    assert record["status"] == status
    if scenario == "intermittent":
        finding = record["findings"][0]
        assert "alpha" in finding["message"]
        command = shlex.split(finding["verify"])
        assert "--schedule-random" in command and "2026" in command and "build" in command
        assert "--output-junit" not in command


def test_ctest_checks_each_invocation_and_keeps_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _compare(
        tmp_path, monkeypatch, "second", "ctest --test-dir first", "ctest --test-dir second"
    )
    assert record["status"] == "failed"
    assert "second" in record["findings"][0]["verify"]
    assert len({r["stdout"] for r in record["tool_runs"]}) == 4 + 2 * (len(shuffled.SEEDS) + 1)


@pytest.mark.parametrize(
    "unsupported",
    [
        "ctest --preset ci",
        "ctest --rerun-failed",
        "ctest --repeat until-pass:3",
        "ctest --test-dir ${{matrix.build}}",
        "ctest --build-and-test test consumer",
    ],
)
def test_ctest_never_substitutes_a_standard_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsupported: str
) -> None:
    record = _compare(tmp_path, monkeypatch, "good", "ctest --test-dir build", unsupported)
    assert record["status"] == "not_run"


def test_project_with_an_explicit_pytest_step_keeps_it(tmp_path: Path) -> None:
    root = _project(tmp_path, "ctest --test-dir build", "pytest checks.py")
    (root / "checks.py").touch()
    (root / "test").mkdir()
    (root / "test/CMakeLists.txt").touch()
    assert not gate_config.plan_pytest(
        root, gate_config.GateConfig(), None, False, model=build_repo_model(root)
    ).skipped


def test_ctest_keeps_selection_and_serializes_parallel_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _compare(tmp_path, monkeypatch, "good", "ctest -j 4 --test-dir build -R '^test name$'")
    assert record["status"] == "passed"
    argv = record["tool_runs"][2]["command"]
    assert "-j" not in argv and "-j1" in argv
    assert argv[argv.index("-R") + 1] == "^test name$"


@pytest.mark.parametrize(
    ("filename", "config"),
    [
        ("pytest.ini", "[pytest]\npython_files = example.py\n"),
        ("setup.cfg", "[tool:pytest]\npython_files = example.py\n"),
        ("tox.ini", "[pytest]\npython_files = example.py\n"),
        ("pyproject.toml", '[tool.pytest.ini_options]\npython_files = ["example.py"]\n'),
        ("pyproject.toml", '[tool.pytest]\npython_files = ["example.py"]\n'),
        ("pytest.toml", '[pytest]\npython_files = ["example.py"]\n'),
    ],
)
def test_pytest_configuration_preserves_nondefault_collection(
    tmp_path: Path, filename: str, config: str
) -> None:
    root = _project(tmp_path, "ctest")
    (root / "test").mkdir()
    (root / "test/native.cpp").touch()
    (root / filename).write_text(config, encoding="utf-8")
    (root / "example.py").write_text("def test_fails():\n    assert False\n", encoding="utf-8")
    assert not gate_config.plan_pytest(
        root, gate_config.GateConfig(), None, False, model=build_repo_model(root)
    ).skipped


def test_a_reused_evidence_directory_does_not_reuse_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(
        tmp_path, "cmake -S . -B build", "cmake --build build", "ctest --test-dir build"
    )
    model = build_repo_model(root)
    evidence = tmp_path / "results"
    context = lanes.LaneContext(root, evidence)

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--help" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="--schedule-random-seed")
        if argv[0] == "cmake":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        report = Path(argv[-1])
        assert not report.exists()
        report.touch()
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    first, second = (flakiness.run(model, context) for _ in range(2))
    assert first["status"] == second["status"] == "not_run"
    assert len(first["tool_runs"]) == len(second["tool_runs"]) == 3
    assert first["tool_runs"][0]["cwd"] != second["tool_runs"][0]["cwd"]
    for record in (first, second):
        workspace = record["tool_runs"][0]["cwd"]
        assert not Path(workspace).exists()
        assert all(run["cwd"] == workspace for run in record["tool_runs"])
    assert first["tool_runs"][-1]["stdout"] != second["tool_runs"][-1]["stdout"]


@pytest.mark.parametrize(("setup", "fails"), [(True, False), (False, False), (True, True)])
def test_cmake_cannot_reuse_a_removed_test_suite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: bool,
    fails: bool,
) -> None:
    # Disabling enable_testing() can leave CTestTestfile.cmake in the old tree
    # even when CMake has configured and built the current sources successfully.
    steps = ["cmake -S . -B build", "cmake --build build"] if setup else []
    root = _project(tmp_path, *steps, "ctest --test-dir build")
    build = root / "build"
    build.mkdir()
    (build / "CMakeCache.txt").touch()
    inventory = build / "CTestTestfile.cmake"
    inventory.write_text("old tests", encoding="utf-8")
    calls: list[tuple[list[str], Path]] = []
    monkeypatch.chdir(root)
    monkeypatch.delenv(doctor_tools.NO_TOOLS_ENV, raising=False)
    monkeypatch.setattr(
        gate_config.shutil,
        "which",
        lambda name, *a, **kw: name if name in {"cmake", "ctest"} else None,
    )

    def run(cmd: list[str], cwd: Path) -> dict:
        calls.append((cmd, cwd))
        text = ""
        if cmd[0] == "ctest":
            if fails and cwd != root:
                text = "1/1 Test #1: new ... ***Failed 0.01 sec\n0% tests passed, 1 tests failed out of 1\n"
                return {"cmd": cmd, "rc": 8, "ok": False, "stdout": text, "stderr": ""}
            text = (
                "1/1 Test #1: old ... Passed 0.00 sec\n100% tests passed, 0 tests failed out of 1\n"
                if (cwd / cmd[2] / "CTestTestfile.cmake").exists()
                else "No tests were found!!!"
            )
        return {"cmd": cmd, "rc": 0, "ok": True, "stdout": text, "stderr": ""}

    def tool(cmd: list[str], cwd: Path, timeout: int | None) -> doctor_tools._Result:
        result = run(cmd, cwd)
        return doctor_tools._Result(result["rc"], result["stdout"], "", 1)

    monkeypatch.setattr(gate, "_run", run)
    monkeypatch.setattr(doctor_tools, "_run", tool)
    gate.main(["fast", "--only", "tests", "--format", "json", "--stable-json"])
    fast = json.loads(capsys.readouterr().out)
    doctor.main(["--no-workspace", "--format", "json"])
    diagnosis = json.loads(capsys.readouterr().out)
    assert (
        fast["verdict"]["decision"]
        == diagnosis["verdict"]["decision"]
        == ("NO_SHIP" if fails else "NOT_RUN")
    )
    if fails:
        assert fast["next_action"]["next_command"] == "python -m sdetkit gate fast --only tests"
        assert diagnosis["findings"][0]["verify"] == ["python", "-m", "sdetkit", "doctor"]
    assert str(root) not in json.dumps(fast)
    assert inventory.read_text(encoding="utf-8") == "old tests"
    if setup:
        assert len(calls) == 6
        assert calls[0][1] != calls[3][1]
        for cmd, folder in calls:
            assert folder != root
            if "-S" in cmd:
                assert cmd[cmd.index("-S") + 1] == str(root)
    else:
        assert not calls


@pytest.mark.parametrize(
    "step",
    [
        "cmake -S . -B ../outside",
        "cmake --preset ci -B ../other",
        "cmake -S ../other -B build",
        "cmake --build ../outside",
        "cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE=../other/toolchain.cmake",
    ],
)
def test_uncertain_build_paths_block_selection(tmp_path: Path, step: str) -> None:
    from sdetkit.suite_readers import unresolved_ctest

    model = build_repo_model(_project(tmp_path, step, "ctest --test-dir build"))
    assert model.test_suites[0].commands == ("ctest --test-dir build",)
    assert unresolved_ctest(model)


@pytest.mark.parametrize(
    "step",
    [
        "cmake -S . -B ../outside",
        "cmake --build ../outside",
        "ctest --test-dir ../outside",
        "ctest --build-and-test src ../outside",
        "ctest --test-dir first --test-dir other",
        "ctest --preset=unknown",
        "ctest --output-junit ../outside.xml",
        "ctest --output-log ../output.log",
    ],
)
def test_script_commands_cannot_bypass_ctest_path_checks(tmp_path: Path, step: str) -> None:
    from sdetkit.repo_model import TestSuite
    from sdetkit.suite_readers import suite_workspace

    commands = (step,) if step.startswith("ctest") else (step, "ctest --test-dir build")
    with suite_workspace(tmp_path, TestSuite("cpp", ".", commands), None) as workspace:
        assert workspace is None


@pytest.mark.parametrize(
    "directory,clean",
    [
        ("build", True),
        ("${sourceDir}/build", True),
        ("../other", False),
        ("$env{BUILD}", False),
    ],
)
def test_preexisting_preset_build_cannot_prove_current_test_execution(
    tmp_path: Path,
    directory: str,
    clean: bool,
) -> None:
    from sdetkit.suite_readers import suite_workspace

    root = _project(tmp_path)
    presets = {
        "version": 3,
        "configurePresets": [{"name": "ci", "binaryDir": directory}],
        "buildPresets": [{"name": "ci", "configurePreset": "ci"}],
        "testPresets": [{"name": "ci", "configurePreset": "ci"}],
    }
    (root / "CMakePresets.json").write_text(json.dumps(presets), encoding="utf-8")
    (suite,) = build_repo_model(root).test_suites
    assert suite.commands[-1] == "ctest --preset ci"
    with suite_workspace(root, suite, None) as workspace:
        assert (workspace is not None) == clean
    build = root / "build"
    build.mkdir()
    (build / "CTestTestfile.cmake").write_text("old tests", encoding="utf-8")
    with suite_workspace(root, suite, None) as workspace:
        assert workspace is None
