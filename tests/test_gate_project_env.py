"""`gate fast` runs a repository's checks in the project's own environment.

On fresh clones of pallets/itsdangerous and pallets/markupsafe, `gate fast` returned
NO_SHIP for code that was fine: pytest ran with SDETKit's interpreter, where the
src-layout project was not installed ("No module named 'itsdangerous'"), and mypy read
numpy stubs from that interpreter's site-packages. Now the gate uses the repository's
`.venv` when there is one, and reports a failure that comes from the environment as
NOT_RUN with the command that sets it up.
"""

from __future__ import annotations

import json
import os
import site
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sdetkit import gate
from sdetkit.gates import project_env
from sdetkit.gates.latest_run import latest_run_path
from sdetkit.gates.project_env import (
    SDETKIT_SOURCE,
    ProjectPython,
    missing_tool_problem,
    mypy_environment_problem,
    own_import_names,
    pytest_environment_problem,
    resolve_project_python,
    setup_command,
    tool_setup_command,
)

NO_ENV: dict[str, str] = {}


def _src_layout_repo(root: Path) -> Path:
    (root / "src/demo").mkdir(parents=True)
    (root / "src/demo/__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "tests").mkdir()
    (root / "tests/test_demo.py").write_text(
        "from demo import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\n'
        'testpaths = ["tests"]\n'
    )
    (root / "uv.lock").write_text("version = 1\n")
    return root


def _venv(root: Path, *, with_project: bool) -> Path:
    """A real .venv that can run pytest (via this interpreter's site dirs), optionally with
    the project installed the way `pip install -e .` would."""

    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
        check=True,
        capture_output=True,
    )
    python = project_env.venv_python(root / ".venv")
    assert python is not None
    out = subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        check=True,
        capture_output=True,
        text=True,
    )
    purelib = Path(out.stdout.strip())
    purelib.mkdir(parents=True, exist_ok=True)
    dirs = [p for p in sys.path if p.endswith(("site-packages", "dist-packages"))]
    dirs += [site.getusersitepackages()]
    (purelib / "host.pth").write_text("\n".join(dirs) + "\n")
    if with_project:
        (purelib / "demo.pth").write_text(str(root / "src") + "\n")
    return python


def _gate(root: Path, *args: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    rc = gate.main(["fast", "--root", str(root), "--format", "json", "--only", *args])
    return rc, json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def _no_active_virtualenv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)


def test_an_uninstalled_project_is_not_run_not_no_ship(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, payload = _gate(_src_layout_repo(tmp_path), "pytest", capsys=capsys)

    assert rc == 2
    assert payload["environment"]["source"] == SDETKIT_SOURCE
    card = payload["next_action"]
    assert card["classification"] == "environment"
    assert "own package 'demo'" in card["first_failure"]
    assert card["next_command"] == "uv sync && python -m sdetkit gate fast"
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"][0].startswith("pytest did not run against this repository")


def test_the_repositorys_venv_runs_the_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _src_layout_repo(tmp_path)
    python = _venv(root, with_project=True)

    rc, payload = _gate(root, "pytest", capsys=capsys)

    assert rc == 0, payload["steps"]
    assert payload["environment"] == {"python": str(python), "source": ".venv"}
    assert payload["steps"][0]["cmd"][:3] == [str(python), "-m", "pytest"]
    assert payload["verdict"]["decision"] == "SHIP"


def test_a_venv_without_pytest_is_not_run(tmp_path: Path) -> None:
    root = _src_layout_repo(tmp_path)
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
        check=True,
        capture_output=True,
    )

    rc = gate.main(["fast", "--root", str(root), "--format", "json", "--only", "pytest"])

    payload = json.loads(latest_run_path(root).read_text())
    assert rc == 2
    [step] = payload["steps"]
    assert step["rc"] is None
    assert step["environment_problem"].startswith("pytest is not installed in the project")
    assert payload["verdict"]["decision"] == "NOT_RUN"


def test_explicit_python_wins_and_must_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _src_layout_repo(tmp_path)
    missing = str(tmp_path / "nope/python")

    rc = gate.main(["fast", "--root", str(root), "--python", missing, "--only", "pytest"])

    assert rc == 2
    assert f"--python {missing} did not run" in capsys.readouterr().err


def test_a_broken_venv_falls_back_with_a_note(tmp_path: Path) -> None:
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").write_text("not an interpreter")

    env = resolve_project_python(tmp_path, environ=NO_ENV)

    assert env.source == SDETKIT_SOURCE and env.executable == sys.executable
    assert env.note.startswith("ignored .venv (")


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell-script stand-in for poetry")
def test_poetrys_environment_outside_the_repository_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "poetry.lock").write_text("")
    python = _venv(tmp_path / "cache", with_project=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "poetry").write_text(f"#!/bin/sh\necho {python}\n")
    (bin_dir / "poetry").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    env = resolve_project_python(repo, environ=NO_ENV)

    assert (env.executable, env.source) == (str(python), "poetry")
    assert "pytest" in env.tools


def test_the_interpreter_sdetkit_runs_in_is_used_directly(tmp_path: Path) -> None:
    if project_env.venv_python(Path(sys.prefix)) is None:
        pytest.skip("this interpreter's prefix has no bin/python")

    env = resolve_project_python(tmp_path, environ={"VIRTUAL_ENV": sys.prefix})

    assert env == ProjectPython(sys.executable, "VIRTUAL_ENV", frozenset(project_env.TOOLS))


def test_sdetkits_mypy_reads_the_projects_packages() -> None:
    without = ProjectPython("/p/.venv/bin/python", ".venv", frozenset({"pytest"}))
    with_mypy = ProjectPython("/p/.venv/bin/python", ".venv", frozenset({"mypy"}))

    assert gate._mypy_command(without, ("src",)) == [
        sys.executable,
        "-m",
        "mypy",
        "src",
        "--python-executable=/p/.venv/bin/python",
    ]
    assert gate._mypy_command(with_mypy, ("src",)) == ["/p/.venv/bin/python", "-m", "mypy", "src"]
    assert without.runner("ruff") == [sys.executable, "-m", "ruff"]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"uv.lock": ""}, "uv sync"),
        ({"poetry.lock": ""}, "poetry install"),
        ({"pdm.lock": ""}, "pdm install"),
        ({"Pipfile.lock": "{}"}, "pipenv install --dev"),
        ({"pyproject.toml": ""}, "python -m venv .venv && .venv/bin/python -m pip install -e ."),
        (
            {"requirements.txt": ""},
            "python -m venv .venv && .venv/bin/python -m pip install -r requirements.txt",
        ),
        ({}, "python -m venv .venv"),
    ],
)
def test_setup_command_follows_the_lockfile(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text)

    assert setup_command(tmp_path) == expected


def test_which_missing_modules_are_the_environment(tmp_path: Path) -> None:
    _src_layout_repo(tmp_path)
    (tmp_path / "flat").mkdir()
    (tmp_path / "flat/__init__.py").write_text("")
    sdetkit_env = ProjectPython(sys.executable, SDETKIT_SOURCE)
    venv = ProjectPython("/p/.venv/bin/python", ".venv", frozenset({"pytest"}))

    assert own_import_names(tmp_path) == {"demo", "flat"}

    def problem(module: str, env: ProjectPython) -> str | None:
        output = f"E   ModuleNotFoundError: No module named '{module}'\n"
        return pytest_environment_problem(output, tmp_path, env)

    assert problem("demo._speedups", venv) is not None
    assert problem("requests", sdetkit_env) is not None
    # Each reason names the interpreter, why it ran the tests and what to do about it.
    assert problem("demo._speedups", venv) == (
        "pytest could not import this project's own package 'demo': the project is not "
        "installed in the project's environment (/p/.venv/bin/python), which ran the tests; "
        "install the project in the project's environment (pip install -e .)"
    )
    assert problem("demo._speedups", sdetkit_env) == (
        "pytest could not import this project's own package 'demo': the project is not "
        f"installed in SDETKit's own interpreter ({sys.executable}), which ran the tests "
        "because no environment of the project's own was found; create the project's "
        "environment and install the project in it"
    )
    assert problem("requests", sdetkit_env) == (
        "pytest could not import 'requests': no environment of the project's own was found, so "
        f"the tests ran with SDETKit's own interpreter ({sys.executable}), which does not have "
        "the project's dependencies; create the project's environment with its dependencies "
        "installed"
    )
    # In the project's own environment a missing dependency may be a real undeclared one.
    assert problem("requests", venv) is None
    # A missing tool is missing_tool_problem's to report.
    assert problem("pytest", sdetkit_env) is None
    assert pytest_environment_problem("1 failed, 3 passed\n", tmp_path, sdetkit_env) is None


def _collection_error(importer: str, module: str) -> str:
    """What pytest prints when ``importer`` fails to import ``module`` while collecting."""

    return (
        "_____________________ ERROR collecting tests/test_demo.py ______________________\n"
        "ImportError while importing test module 'tests/test_demo.py'.\n"
        "Traceback:\n"
        "/usr/lib/python3.12/importlib/__init__.py:90: in import_module\n"
        "    return _bootstrap._gcd_import(name[level:], package, level)\n"
        f"{importer}:1: in <module>\n"
        f"    import {module}\n"
        f"E   ModuleNotFoundError: No module named '{module}'\n"
        "ERROR tests/test_demo.py\n"
    )


def test_a_test_that_imports_a_module_its_package_lacks_is_a_code_failure(
    tmp_path: Path,
) -> None:
    """The planted `test_loading_error`: a test imports `demo.missing_module`. Python names the
    submodule only once `demo` itself loaded, and the checkout has no such module: the test's
    import is wrong. It read "the project is not installed" (NOT_RUN), and was counted as a
    failure only because the project_checks lane made a blocker of every failed step."""

    _src_layout_repo(tmp_path)
    # A comment is no pattern, and an ignored directory is not the module.
    (tmp_path / ".gitignore").write_text("# see docs/missing_module.py\nbuild/\n.venv/\n")
    output = _collection_error("tests/test_demo.py", "demo.missing_module")

    for env in (
        ProjectPython(sys.executable, SDETKIT_SOURCE),
        ProjectPython("/p/.venv/bin/python", ".venv", frozenset({"pytest"})),
    ):
        assert pytest_environment_problem(output, tmp_path, env) is None


def test_a_build_that_compiles_nothing_does_not_excuse_the_missing_module(tmp_path: Path) -> None:
    """A setuptools project with a setup.py and build requirements, none of which compiles an
    extension: the install writes no module, so the test's import is still the code's fault."""

    _src_layout_repo(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=61", "setuptools-scm>=8"]\n'
        'build-backend = "setuptools.build_meta"\n\n[project]\nname = "demo"\n'
        'dynamic = ["version"]\n\n[tool.setuptools_scm]\n'
    )
    (tmp_path / "setup.py").write_text("from setuptools import setup\n\nsetup()\n")
    output = _collection_error("tests/test_demo.py", "demo.missing_module")
    env = ProjectPython("/p/.venv/bin/python", ".venv", frozenset({"pytest"}))

    assert pytest_environment_problem(output, tmp_path, env) is None


def test_an_extension_that_is_not_built_yet_reads_not_run_not_no_ship(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test imports the package's C extension, which setup.py compiles from csrc/: until the
    project is installed the module does not exist, and the tests say nothing about the code.
    It read NO_SHIP ("No module named 'demo._speedups'") once a test file's import of a missing
    module counted as a code failure."""

    root = _src_layout_repo(tmp_path)
    (root / "uv.lock").unlink()
    # No [project] name, as in the planted matrix: the checkout is not judged as installed.
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (root / "setup.py").write_text(
        "from setuptools import Extension, setup\n\n"
        'setup(ext_modules=[Extension("demo._speedups", ["csrc/speedups.c"])])\n'
    )
    (root / "csrc").mkdir()
    (root / "csrc/speedups.c").write_text("/* demo._speedups */\n")
    # The tests import the package from the checkout, so only the compiled module is missing.
    (root / "tests/conftest.py").write_text(
        "import sys\nfrom pathlib import Path\n\n"
        'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))\n'
    )
    (root / "tests/test_speedups.py").write_text(
        "from demo._speedups import fast_add\n\n\ndef test_fast_add():\n"
        "    assert fast_add(1, 2) == 3\n"
    )

    rc, payload = _gate(root, "pytest", capsys=capsys)

    assert (rc, payload["verdict"]["decision"]) == (2, "NOT_RUN")
    [step] = payload["steps"]
    assert "own package 'demo'" in step["environment_problem"]


@pytest.mark.parametrize(
    ("files", "importer"),
    [
        # A compiled extension the install builds from its source beside the package.
        ({"src/demo/missing_module.pyx": ""}, "tests/test_demo.py"),
        ({"src/demo/missing_module/__init__.pyi": ""}, "tests/test_demo.py"),
        # A module the build writes: a version file, or anything the repository ignores.
        (
            {
                "pyproject.toml": '[tool.setuptools_scm]\nversion_file = "src/demo/missing_module.py"\n'
            },
            "tests/test_demo.py",
        ),
        ({".gitignore": "build/\n*_module.py\n"}, "tests/test_demo.py"),
        # The package's own code imports it: the install may provide it.
        ({}, "src/demo/__init__.py"),
        # The build compiles extension modules from sources kept away from the package: the
        # checkout has no `missing_module.*` beside it until the install builds one.
        (
            {
                "setup.py": "from setuptools import Extension, setup\n\nsetup(ext_modules="
                '[Extension("demo.missing_module", ["csrc/speedups.c"])])\n',
                "csrc/speedups.c": "",
            },
            "tests/test_demo.py",
        ),
        (
            {
                "pyproject.toml": '[build-system]\nrequires = ["maturin>=1.5"]\n'
                'build-backend = "maturin"\n\n[project]\nname = "demo"\nversion = "0.1.0"\n',
                "Cargo.toml": '[package]\nname = "demo"\n',
                "rust/lib.rs": "",
            },
            "tests/test_demo.py",
        ),
        (
            {
                "pyproject.toml": "[build-system]\n"
                'requires = ["scikit-build-core", "pybind11"]\n'
                'build-backend = "scikit_build_core.build"\n\n'
                '[project]\nname = "demo"\nversion = "0.1.0"\n',
                "CMakeLists.txt": "pybind11_add_module(missing_module cpp/bindings.cpp)\n",
            },
            "tests/test_demo.py",
        ),
    ],
    ids=[
        "extension-source",
        "stub-package",
        "version-file",
        "ignored",
        "package-import",
        "c-extension-elsewhere",
        "rust-extension",
        "cmake-extension",
    ],
)
def test_a_module_the_install_may_provide_is_still_the_environment(
    tmp_path: Path, files: dict[str, str], importer: str
) -> None:
    _src_layout_repo(tmp_path)
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    output = _collection_error(importer, "demo.missing_module")
    env = ProjectPython(sys.executable, SDETKIT_SOURCE)

    assert pytest_environment_problem(output, tmp_path, env) == (
        "pytest could not import this project's own package 'demo': the project is not "
        f"installed in SDETKit's own interpreter ({sys.executable}), which ran the tests "
        "because no environment of the project's own was found; create the project's "
        "environment and install the project in it"
    )


def test_a_tool_the_interpreter_does_not_have_is_the_environment() -> None:
    python = "/p/.venv/bin/python"
    venv = ProjectPython(python, ".venv", frozenset({"pytest"}))

    # `python -m pytest` with no pytest prints the name without quotes.
    assert missing_tool_problem(f"{python}: No module named pytest\n", "pytest", python, venv) == (
        f"pytest is not installed in the project's environment ({python}), which ran it; "
        "install pytest in the project's environment"
    )
    assert missing_tool_problem("No module named 'ruff'", "ruff", python, venv) is not None
    # A module the code under test imports is not the tool, and neither is a plugin.
    assert missing_tool_problem("E   No module named 'requests'\n", "pytest", python, venv) is None
    assert missing_tool_problem("No module named 'pytest_cov'\n", "pytest", python, venv) is None
    assert missing_tool_problem("Found 2 errors in 1 file\n", "mypy", python, venv) is None


def test_a_missing_tool_says_which_interpreter_ran_it_and_what_to_do() -> None:
    sdetkit_python = sys.executable
    project_python = "/p/.venv/bin/python"
    output = "No module named 'ruff'\n"

    # No environment of the project's own: SDETKit's interpreter ran the tool.
    none_found = missing_tool_problem(
        output, "ruff", sdetkit_python, ProjectPython(sdetkit_python, SDETKIT_SOURCE)
    )
    # The project has an environment, but no ruff in it: SDETKit's own ran instead.
    fell_back = missing_tool_problem(
        output,
        "ruff",
        sdetkit_python,
        ProjectPython(project_python, ".venv", frozenset({"pytest"})),
    )
    # The project's own environment ran the tool and does not have it.
    in_project = missing_tool_problem(
        output,
        "ruff",
        project_python,
        ProjectPython(project_python, ".venv", frozenset({"ruff"})),
    )

    assert none_found == (
        f"ruff is not installed in SDETKit's own interpreter ({sdetkit_python}), which ran it "
        "because no environment of the project's own was found; create the project's "
        "environment and install ruff in it"
    )
    assert fell_back == (
        f"ruff is not installed in the project's environment ({project_python}) or in SDETKit's "
        f"own interpreter ({sdetkit_python}), which ran it instead; install ruff in the "
        "project's environment"
    )
    assert in_project == (
        f"ruff is not installed in the project's environment ({project_python}), which ran it; "
        "install ruff in the project's environment"
    )


def _fake_interpreter(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    python = directory / "python3"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    return python


@pytest.mark.skipif(sys.platform == "win32", reason="uses shell-script stand-ins for python")
def test_a_pre_commit_hook_uses_the_developers_interpreter_not_the_hooks(
    tmp_path: Path,
) -> None:
    # pre-commit installs SDETKit in its own environment, marks it with an install-state
    # file, points VIRTUAL_ENV at it and puts its bin directory first on PATH.
    hook_env = tmp_path / "cache/repoabc/py_env-python3"
    _fake_interpreter(hook_env / "bin")
    (hook_env / ".install_state_v2").write_text("")
    developer = _fake_interpreter(tmp_path / "home/venv/bin")
    path = os.pathsep.join([str(hook_env / "bin"), str(developer.parent)])
    in_hook = {"PRE_COMMIT": "1", "VIRTUAL_ENV": str(hook_env), "PATH": path}
    repo = tmp_path / "repo"
    repo.mkdir()

    assert project_env._candidates(repo, None, in_hook) == [(str(developer), "PATH")]
    # A repository .venv still comes first.
    venv_python = _fake_interpreter(repo / ".venv/bin")
    (repo / ".venv/bin/python3").rename(repo / ".venv/bin/python")
    assert project_env._candidates(repo, None, in_hook)[0] == (
        str(venv_python.with_name("python")),
        ".venv",
    )
    (repo / ".venv/bin/python").unlink()
    # Outside pre-commit, or for an environment pre-commit did not build, VIRTUAL_ENV is
    # the developer's own.
    (hook_env / "bin/python3").rename(hook_env / "bin/python")
    outside = {"VIRTUAL_ENV": str(hook_env), "PATH": path}
    assert project_env._candidates(repo, None, outside) == [
        (str(hook_env / "bin/python"), "VIRTUAL_ENV")
    ]
    (hook_env / ".install_state_v2").unlink()
    assert project_env._candidates(repo, None, in_hook) == [
        (str(hook_env / "bin/python"), "VIRTUAL_ENV")
    ]


def test_mypy_errors_only_in_installed_packages_are_the_environment(tmp_path: Path) -> None:
    numpy = "/usr/lib/python3/dist-packages/numpy/__init__.pyi:737: error: Type statement\n"
    venv_stub = ".venv/lib/python3.13/site-packages/x/__init__.pyi:1: error: bad [syntax]\n"
    ours = "src/demo/__init__.py:3: error: Incompatible return value [return-value]\n"

    assert "numpy/__init__.pyi" in (mypy_environment_problem(numpy, tmp_path) or "")
    assert mypy_environment_problem(venv_stub, tmp_path) is not None
    assert mypy_environment_problem(ours, tmp_path) is None
    assert mypy_environment_problem(numpy + ours, tmp_path) is None
    assert mypy_environment_problem("Success: no issues found\n", tmp_path) is None


def test_a_code_failure_outranks_an_environment_problem(tmp_path: Path) -> None:
    payload: dict[str, Any] = {
        "profile": "fast",
        "ok": False,
        "failed_steps": ["mypy", "pytest"],
        "steps": [
            {
                "id": "mypy",
                "ok": False,
                "stdout": "",
                "stderr": "",
                "environment_problem": "mypy read numpy",
                "next_command": "uv sync && python -m sdetkit gate fast",
            },
            {"id": "pytest", "ok": False, "stdout": "FAILED tests/test_a.py::test_x", "stderr": ""},
        ],
    }

    gate._attach_next_action(payload)
    gate._attach_verdict(payload, source="gate fast", root=tmp_path)

    assert payload["next_action"]["classification"] != "environment"
    assert payload["verdict"]["decision"] == "NO_SHIP"


def test_a_code_failure_outranks_a_failing_doctor(tmp_path: Path) -> None:
    # doctor runs first; its setup findings must not hide the failing test behind them.
    doctor_card = {
        "classification": "ci_workflows",
        "first_failure": "missing workflow groups: ci, quality, security",
        "next_command": "Add minimal CI workflow",
    }
    payload: dict[str, Any] = {
        "profile": "fast",
        "ok": False,
        "failed_steps": ["doctor", "pytest"],
        "steps": [
            {
                "id": "doctor",
                "ok": False,
                "stdout": json.dumps({"ok": False, "next_action": doctor_card}),
                "stderr": "",
            },
            {
                "id": "pytest",
                "ok": False,
                "stdout": "FAILED tests/test_a.py::test_x - assert 1 == 2",
                "stderr": "",
            },
        ],
    }

    gate._attach_next_action(payload)

    assert payload["next_action"]["classification"] != "ci_workflows"
    assert "tests/test_a.py" in payload["next_action"]["first_failure"]


def test_stable_json_leaves_out_the_machine_specific_environment() -> None:
    payload = {"root": "/r", "steps": [], "environment": {"python": "/r/.venv/bin/python"}}

    assert "environment" not in gate._normalize_gate_payload(payload)


def _install_fake_demo(python: Path, version: str, *, editable_root: Path | None = None) -> None:
    """Install a `demo` distribution into a venv: a released copy, or an editable checkout."""

    out = subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        check=True,
        capture_output=True,
        text=True,
    )
    purelib = Path(out.stdout.strip())
    dist_info = purelib / f"demo-{version}.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: demo\nVersion: {version}\n")
    if editable_root is None:
        (purelib / "demo").mkdir()
        (purelib / "demo/__init__.py").write_text("def add(a, b):\n    return a - b\n")
        return
    (purelib / "demo.pth").write_text(str(editable_root / "src") + "\n")
    direct = {"url": editable_root.as_uri(), "dir_info": {"editable": True}}
    (dist_info / "direct_url.json").write_text(json.dumps(direct))


def test_a_project_missing_from_sdetkits_interpreter_is_not_this_checkout(tmp_path: Path) -> None:
    root = _src_layout_repo(tmp_path)

    problem = project_env.checkout_problem(root, ProjectPython(sys.executable, SDETKIT_SOURCE))
    in_venv = project_env.checkout_problem(
        root, ProjectPython(str(_venv(root, with_project=False)), ".venv")
    )

    assert problem is not None and problem.installed is False
    assert problem.reason == (
        f"demo is not installed in SDETKit's own interpreter ({sys.executable}), which ran the "
        "checks because no environment of the project's own was found, so demo's dependencies "
        "are missing there; create the project's environment and install demo in it"
    )
    # In the project's own environment a missing install shows up in pytest's own output.
    assert in_venv is None


def test_another_installed_copy_is_not_this_checkout(tmp_path: Path) -> None:
    root = _src_layout_repo(tmp_path)
    python = _venv(root, with_project=False)
    _install_fake_demo(python, "9.9")

    problem = project_env.checkout_problem(root, ProjectPython(str(python), ".venv"))

    assert problem is not None and problem.installed is True
    assert "imported demo 9.9 installed at" in problem.reason


@pytest.mark.parametrize("editable", [True, False])
def test_an_editable_install_or_a_wheel_of_this_version_is_this_checkout(
    tmp_path: Path, editable: bool
) -> None:
    root = _src_layout_repo(tmp_path)
    python = _venv(root, with_project=False)
    _install_fake_demo(python, "0.1.0", editable_root=root if editable else None)

    assert project_env.checkout_problem(root, ProjectPython(str(python), ".venv")) is None


def test_tests_that_ran_against_another_copy_are_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _src_layout_repo(tmp_path)
    _install_fake_demo(_venv(root, with_project=False), "9.9")

    rc, payload = _gate(root, "pytest", capsys=capsys)

    assert rc == 2
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert "imported demo 9.9" in payload["next_action"]["first_failure"]
    assert payload["next_action"]["next_command"] == "uv sync && python -m sdetkit gate fast"


@pytest.mark.parametrize(("installed", "marked"), [(True, {"pytest"}), (False, {"mypy", "pytest"})])
def test_mypy_is_only_excused_when_the_project_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed: bool, marked: set[str]
) -> None:
    problem = project_env.CheckoutProblem("not this checkout", installed=installed)
    monkeypatch.setattr(gate, "checkout_problem", lambda root, env: problem)
    steps = [
        {"id": "ruff", "ok": False},
        {"id": "mypy", "ok": False},
        {"id": "pytest", "ok": False},
        {"id": "pytest-passing", "ok": True},
    ]

    gate._mark_checkout_problem(steps, tmp_path, ProjectPython(sys.executable, ".venv"), "x")

    assert {s["id"] for s in steps if s.get("environment_problem")} == marked


def test_the_project_identity_follows_pyproject(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"

    assert project_env.project_identity(tmp_path) is None
    pyproject.write_text('[project]\nname = "a"\nversion = "1.0"\n')
    assert project_env.project_identity(tmp_path) == ("a", "1.0")
    pyproject.write_text('[project]\nname = "a"\ndynamic = ["version"]\n')
    assert project_env.project_identity(tmp_path) == ("a", None)
    pyproject.write_text('[tool.poetry]\nname = "b"\nversion = "2.0"\n')
    assert project_env.project_identity(tmp_path) == ("b", "2.0")


# psf/requests at 76dfda3d: ruff runs only from pre-commit (ruff-pre-commit v0.16.4), and
# requirements-dev.txt has no ruff. gate fast read NOT_RUN and told the user to reinstall
# requirements-dev.txt, which came back to the same NOT_RUN.
REQUESTS_PRE_COMMIT = """\
exclude: 'docs/|ext/'
repos:
-   repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v4.4.0
    hooks:
    -   id: check-yaml
-   repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.16.4
    hooks:
    -   id: ruff-check
        args: [--fix]
    -   id: ruff-format
        exclude: tests/test_lowlevel.py
"""
PIN_RUFF = ".venv/bin/python -m pip install ruff==0.16.4"


def _requests_like(root: Path, *, code: str = "__version__ = '2.33.0'\n") -> Path:
    (root / "src/requests").mkdir(parents=True)
    (root / "src/requests/__init__.py").write_text(code, encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests/test_requests.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "requests"\nversion = "2.33.0"\n\n[tool.ruff]\nline-length = 88\n',
        encoding="utf-8",
    )
    (root / "requirements-dev.txt").write_text(
        "-e .[socks]\npytest>=2.8.0,<9\npytest-cov\npytest-httpbin==2.1.0\nwheel\n",
        encoding="utf-8",
    )
    (root / ".pre-commit-config.yaml").write_text(REQUESTS_PRE_COMMIT, encoding="utf-8")
    return root


def _ruff_is_missing(monkeypatch: pytest.MonkeyPatch, calls: list[list[str]]) -> None:
    """Every `python -m ruff` says what Python says when ruff is not installed; every command
    gate fast runs is kept in ``calls``."""

    real = gate._run

    def fake_run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append([str(part) for part in cmd])
        if cmd[1:3] == ["-m", "ruff"]:
            return {
                "cmd": cmd,
                "rc": 1,
                "ok": False,
                "duration_ms": 1,
                "stdout": "",
                "stderr": f"{cmd[0]}: No module named ruff\n",
            }
        return real(cmd, cwd, env)

    monkeypatch.setattr(gate, "_run", fake_run)


def _project_env(monkeypatch: pytest.MonkeyPatch, env: ProjectPython) -> None:
    monkeypatch.setattr(gate, "resolve_project_python", lambda root, explicit=None: env)


def test_a_ruff_pinned_only_by_pre_commit_names_the_pinned_version(tmp_path: Path) -> None:
    root = _requests_like(tmp_path)

    assert tool_setup_command(root, "ruff") == PIN_RUFF


def test_a_missing_ruff_reads_not_run_with_the_command_that_installs_the_pinned_ruff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _requests_like(tmp_path)
    venv = str(root / ".venv/bin/python")
    _project_env(monkeypatch, ProjectPython(venv, ".venv", frozenset({"pytest"})))
    calls: list[list[str]] = []
    _ruff_is_missing(monkeypatch, calls)

    rc, payload = _gate(root, "ruff,ruff_format", capsys=capsys)

    assert rc == 2
    verdict = payload["verdict"]
    assert verdict["decision"] == "NOT_RUN"
    assert verdict["next_action"] == f"{PIN_RUFF} && python -m sdetkit gate fast"
    assert payload["next_action"]["next_command"] == verdict["next_action"]
    assert verdict["reasons"] == [
        f"{step} did not run against this repository: ruff is not installed in the project's "
        f"environment ({venv}) or in SDETKit's own interpreter ({sys.executable}), which ran it "
        f"instead; install ruff in the project's environment: {PIN_RUFF}"
        for step in ("ruff", "ruff_format")
    ]
    # The command is printed, never run: gate fast installs nothing, so a ruff other than the
    # pinned one can never make this project read SHIP.
    assert calls and not any("install" in cmd or "sync" in cmd for cmd in calls)


class _RecordingPopen(subprocess.Popen):  # type: ignore[type-arg]
    """subprocess.Popen that keeps the command of every process it starts in ``started``."""

    started: list[list[str]] = []

    def __init__(self, args: Any, *rest: Any, **kwargs: Any) -> None:
        words = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
        self.started.append([os.fsdecode(word) for word in words])
        super().__init__(args, *rest, **kwargs)


def _record_processes(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every process any code in this interpreter starts from here on (subprocess.run and its
    kin all go through subprocess.Popen), not only the ones a module's own runner starts."""

    started: list[list[str]] = []
    monkeypatch.setattr(_RecordingPopen, "started", started)
    monkeypatch.setattr(subprocess, "Popen", _RecordingPopen)
    return started


def _installs(command: list[str]) -> bool:
    """A command that adds packages to an environment: pip, uv, Poetry, PDM or Pipenv."""

    programs = {Path(word).name.lower().removesuffix(".exe") for word in command[:1]}
    return bool(
        {"install", "sync", "add"} & set(command)
        or programs & {"pip", "pip3", "uv", "poetry", "pdm", "pipenv"}
        or "pip" in command
    )


def test_gate_fast_doctor_and_the_lane_run_none_of_the_commands_they_print(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The spec's policy: sdetkit prints the install and runs none of it. A ruff installed by
    sdetkit itself would run on requests while its strict pyright is never modeled (a false
    SHIP), and could be another version than the one the project pins."""

    from sdetkit import doctor_tools
    from sdetkit.front_door import common, project_checks
    from sdetkit.gates.gate_config import GateConfig
    from sdetkit.lanes import LaneContext
    from sdetkit.repo_model import build_repo_model

    root = _requests_like(tmp_path / "requests")
    env = ProjectPython(str(root / ".venv/bin/python"), ".venv", frozenset({"pytest"}))
    _project_env(monkeypatch, env)
    _ruff_is_missing(monkeypatch, [])
    model = build_repo_model(root)
    started = _record_processes(monkeypatch)

    rc, payload = _gate(root, "ruff,ruff_format", capsys=capsys)

    assert (rc, payload["verdict"]["decision"]) == (2, "NOT_RUN")
    assert PIN_RUFF in payload["verdict"]["next_action"]

    def doctor_ruff_missing(
        cmd: list[str], root: Path, timeout: int | None, extra_env: dict[str, str] | None = None
    ) -> doctor_tools._Result:
        return doctor_tools._Result(1, "", f"{cmd[0]}: No module named ruff\n", 1)

    monkeypatch.setattr(doctor_tools, "_run", doctor_ruff_missing)
    runner = doctor_tools._Runner(root, timeout=None, progress=None)
    runner.ruff(env, GateConfig(), f"{setup_command(root)} && python -m sdetkit doctor")
    [ruff] = runner.report.runs
    assert ruff.status == doctor_tools.NOT_RUN and PIN_RUFF in ruff.next_command

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    tool_run = {"command": ["python", "-m", "sdetkit", "gate", "fast"], "cwd": str(root),
                "rc": 2, "duration": 0.1, "stdout": "", "stderr": "", "interpreter": "python"}  # fmt: skip
    monkeypatch.setattr(
        common, "run_report", lambda ctx, args, name: (tool_run, tool_run["command"], payload)
    )
    record = project_checks.LANE.run(model, LaneContext(root=root, evidence_dir=evidence))
    assert record["status"] == "not_run" and PIN_RUFF in record["setup_command"]

    assert started, "gate fast started no process at all: the recorder is not in place"
    assert [command for command in started if _installs(command)] == []


def test_without_a_project_environment_the_command_creates_it_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _requests_like(tmp_path)
    monkeypatch.delenv("PRE_COMMIT", raising=False)
    _ruff_is_missing(monkeypatch, [])

    rc, payload = _gate(root, "ruff", capsys=capsys)

    assert (rc, payload["environment"]["source"]) == (2, SDETKIT_SOURCE)
    assert payload["verdict"]["next_action"] == (
        "python -m venv .venv && .venv/bin/python -m pip install -e . -r requirements-dev.txt"
        f" && {PIN_RUFF} && python -m sdetkit gate fast"
    )


def test_once_the_printed_ruff_is_installed_the_planted_unused_import_reads_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _requests_like(tmp_path, code="import os\n\n__version__ = '2.33.0'\n")
    venv = str(root / ".venv/bin/python")
    _project_env(monkeypatch, ProjectPython(venv, ".venv", frozenset({"pytest"})))
    real_run = gate._run
    _ruff_is_missing(monkeypatch, [])

    rc, missing = _gate(root, "ruff", capsys=capsys)

    assert (rc, missing["verdict"]["decision"]) == (2, "NOT_RUN")
    # The user runs the printed command. Installing needs the network, so the test stands in
    # for it: ruff is now in the project's environment (this interpreter has it).
    monkeypatch.setattr(gate, "_run", real_run)
    _project_env(monkeypatch, ProjectPython(sys.executable, ".venv", frozenset(project_env.TOOLS)))

    rc, payload = _gate(root, "ruff", capsys=capsys)

    assert (rc, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    [step] = payload["steps"]
    assert step["id"] == "ruff" and not step.get("environment_problem")
    output = step["stdout"].replace("\\", "/")
    assert "F401" in output and "src/requests/__init__.py:1:8" in output


def test_a_missing_tools_reason_ends_with_the_command_that_installs_it() -> None:
    python = "/p/.venv/bin/python"
    venv = ProjectPython(python, ".venv", frozenset({"pytest"}))

    problem = missing_tool_problem(
        "No module named 'mypy'\n", "mypy", python, venv, install="uv sync --group mypy"
    )

    assert problem == (
        f"mypy is not installed in the project's environment ({python}), which ran it; "
        "install mypy in the project's environment: uv sync --group mypy"
    )
