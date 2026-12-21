"""Plain `sdetkit doctor` runs the project's tests, linter and type checker and reports each problem.

The sample project has one failing test, one type error and one unused import. Before this
change doctor scored it 100% and printed "No immediate blockers detected", because none of its
checks ran the project's code.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path

import pytest

from sdetkit import doctor, doctor_tools
from sdetkit.doctor_tools import NO_TOOLS_ENV, run_tools
from sdetkit.tool_readers import read_junit, read_mypy, read_ruff, read_ruff_format

needs_tools = pytest.mark.skipif(
    not (find_spec("ruff") and find_spec("mypy")), reason="needs ruff and mypy installed"
)

PYPROJECT = """[project]
name = "shop"
version = "0.1.0"

[tool.ruff]
line-length = 100

[tool.mypy]
files = ["src"]

[tool.pytest.ini_options]
pythonpath = ["src"]
"""

BROKEN_CART = """import os


def total(prices: list[float], discount: float = 0.0) -> float:
    subtotal = sum(prices)
    return subtotal - subtotal * discount / 10


def count(items: list[str]) -> int:
    return ",".join(items)
"""

FIXED_CART = """def total(prices: list[float], discount: float = 0.0) -> float:
    subtotal = sum(prices)
    return subtotal - subtotal * discount


def count(items: list[str]) -> int:
    return len(items)
"""

TESTS = """from shop.cart import total


def test_total_with_ten_percent_discount():
    assert total([100.0], discount=0.10) == 90.0


def test_total_without_discount():
    assert total([1.0, 2.0]) == 3.0
"""

# A conftest that leaves a mark when pytest imports it: the project's code ran.
MARKING_CONFTEST = """from pathlib import Path

Path(__file__).with_name("conftest-ran").write_text("yes", encoding="utf-8")
"""


def _shop(root: Path, *, cart: str = BROKEN_CART, pyproject: str = PYPROJECT) -> Path:
    (root / "src" / "shop").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (root / "src" / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "shop" / "cart.py").write_text(cart, encoding="utf-8")
    (root / "tests" / "test_cart.py").write_text(TESTS, encoding="utf-8")
    return root


RunDoctor = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run_doctor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunDoctor:
    # tests/conftest.py turns tool runs off for the rest of the suite.
    monkeypatch.delenv(NO_TOOLS_ENV, raising=False)

    def run(root: Path, *args: str) -> tuple[int, str, str]:
        monkeypatch.chdir(root)
        rc = doctor.main(["--no-workspace", *args])
        captured = capsys.readouterr()
        return rc, captured.out, captured.err

    return run


@needs_tools
def test_doctor_reports_each_problem_with_its_place_and_the_tools_words(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _shop(tmp_path / "shop")

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    assert payload["ok"] is False
    assert payload["schema_version"] == "sdetkit.doctor.v3"
    # The checkup's keys stay for the readers of doctor's JSON.
    assert {"checks", "quality", "score", "judgment"} <= set(payload)
    places = [
        (item["tool"], item["location"]["file"], item["location"]["line"], item["code"])
        for item in payload["findings"]
    ]
    assert places == [
        ("pytest", "tests/test_cart.py", 5, "AssertionError"),
        ("mypy", "src/shop/cart.py", 10, "return-value"),
        ("ruff", "src/shop/cart.py", 1, "F401"),
    ]
    test, types, lint = payload["findings"]
    assert test["id"] == "pytest:tests/test_cart.py::test_total_with_ten_percent_discount"
    assert test["evidence"]["source_line"] == "assert total([100.0], discount=0.10) == 90.0"
    assert test["evidence"]["output"][0] == "assert 99.0 == 90.0"
    assert "where 99.0 = total([100.0], discount=0.1)" in test["evidence"]["output"][1]
    assert test["evidence"]["comparison"] == {
        "expected": "90.0",
        "got": "99.0",
        "from": "total([100.0], discount=0.1)",
    }
    assert test["evidence"]["called"] == [{"name": "total", "file": "src/shop/cart.py", "line": 4}]
    assert test["fix"]["text"] == (
        "make total([100.0], discount=0.1) return 90.0, or correct the expected value"
    )
    assert types["symbol"] == "count"
    assert types["location"]["column"] == 12
    assert types["message"] == 'Incompatible return value type (got "str", expected "int")'
    assert types["evidence"]["source_line"] == 'return ",".join(items)'
    assert lint["message"] == "`os` imported but unused"
    assert lint["fix"]["safe"] is True
    assert [(run["tool"], run["status"]) for run in payload["tool_runs"]] == [
        ("ruff", "failed"),
        ("ruff format", "passed"),
        ("mypy", "failed"),
        ("pytest", "failed"),
        ("secrets scan", "passed"),
    ]
    assert payload["tool_runs"][3]["summary"] == "1 failed, 1 passed"
    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert payload["next_action"]["first_failure"] == test["id"]


@needs_tools
def test_each_verify_command_fails_now_and_passes_after_the_fix(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _shop(tmp_path / "shop")
    _, out, _ = run_doctor(root, "--format", "json")
    commands = [item["verify"] for item in json.loads(out)["findings"]]

    def exit_code(command: list[str]) -> int:
        return subprocess.run(command, cwd=root, capture_output=True, check=False).returncode

    assert len(commands) == 3
    assert [exit_code(command) for command in commands] == [1, 1, 1]

    (root / "src" / "shop" / "cart.py").write_text(FIXED_CART, encoding="utf-8")

    assert [exit_code(command) for command in commands] == [0, 0, 0]


@needs_tools
def test_the_text_report_leads_with_the_problems(tmp_path: Path, run_doctor: RunDoctor) -> None:
    root = _shop(tmp_path / "shop")

    rc, out, err = run_doctor(root)

    lines = out.splitlines()
    assert rc == 2
    assert lines[0].startswith("shop: 3 problems found by pytest, mypy and ruff (ran in ")
    assert "1  FAILING TEST  tests/test_cart.py::test_total_with_ten_percent_discount" in lines
    assert "   tests/test_cart.py:5 | assert total([100.0], discount=0.10) == 90.0" in lines
    # The finding says what the test expected and got, and the project code the line calls,
    # instead of repeating pytest's own assertion lines.
    first = lines.index("1  FAILING TEST  tests/test_cart.py::test_total_with_ten_percent_discount")
    assert lines[first + 2 : first + 5] == [
        "   expected 90.0, got 99.0 from total([100.0], discount=0.1)",
        "   called on that line: total() at src/shop/cart.py:4",
        "   fix: make total([100.0], discount=0.1) return 90.0, or correct the expected value",
    ]
    assert "2  TYPE ERROR  src/shop/cart.py:10:12 in count()  [return-value]" in lines
    assert "3  LINT  src/shop/cart.py:1:8  F401 `os` imported but unused" in lines
    assert any(line.startswith("verdict: NO_SHIP") for line in lines)
    # The checkup's score and its generic advice no longer lead the report.
    assert "doctor score" not in out
    assert "premium delivery quality" not in out
    # Each tool says on stderr when it starts and how it ended.
    assert "doctor: running pytest..." in err


@needs_tools
def test_checkup_is_todays_doctor_and_runs_no_project_code(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _shop(tmp_path / "shop")
    (root / "conftest.py").write_text(MARKING_CONFTEST, encoding="utf-8")

    rc, out, _ = run_doctor(root, "--checkup", "--format", "json")

    payload = json.loads(out)
    assert rc == 0
    assert payload["schema_version"] == "sdetkit.doctor.v2"
    assert not {"findings", "tool_runs", "verdict"} & set(payload)
    assert not (root / "conftest-ran").exists()

    run_doctor(root, "--quick", "--format", "json")
    assert not (root / "conftest-ran").exists()  # --quick runs no tests either

    run_doctor(root, "--format", "json")
    assert (root / "conftest-ran").exists()


@needs_tools
def test_the_guard_variable_turns_the_tool_runs_off(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _shop(tmp_path / "shop")
    (root / "conftest.py").write_text(MARKING_CONFTEST, encoding="utf-8")
    monkeypatch.setenv(NO_TOOLS_ENV, "1")

    rc, out, _ = run_doctor(root, "--format", "json")

    assert rc == 0
    assert "tool_runs" not in json.loads(out)
    assert not (root / "conftest-ran").exists()


def test_a_test_suite_that_runs_doctor_does_not_run_itself_again(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = tmp_path / "selfcheck"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "selfcheck"\nversion = "0"\n', encoding="utf-8"
    )
    (root / "tests" / "test_doctor.py").write_text(
        "import json\nimport subprocess\nimport sys\n\n\n"
        "def test_doctor_inside_the_suite_gives_the_checkup():\n"
        "    proc = subprocess.run(\n"
        '        [sys.executable, "-m", "sdetkit", "doctor", "--no-workspace", "--format", "json"],\n'
        "        capture_output=True, text=True, check=False,\n"
        "    )\n"
        '    assert "tool_runs" not in json.loads(proc.stdout)\n',
        encoding="utf-8",
    )

    _, out, _ = run_doctor(root, "--timeout", "300", "--format", "json")

    [pytest_run] = [run for run in json.loads(out)["tool_runs"] if run["tool"] == "pytest"]
    assert pytest_run["status"] == "passed"
    assert pytest_run["summary"] == "1 passed"


@needs_tools
def test_doctor_changes_no_file_even_when_ruff_is_set_to_fix(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    pyproject = PYPROJECT.replace("line-length = 100", "line-length = 100\nfix = true")
    root = _shop(tmp_path / "shop", pyproject=pyproject)
    before = {path: path.read_bytes() for path in root.rglob("*.py")}

    _, out, _ = run_doctor(root, "--quick", "--format", "json")

    assert {path: path.read_bytes() for path in before} == before
    assert [item["code"] for item in json.loads(out)["findings"]] == ["return-value", "F401"]


@needs_tools
def test_quick_skips_the_tests_and_does_not_call_the_project_healthy(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _shop(tmp_path / "shop", cart=FIXED_CART)

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert rc == 0
    assert payload["findings"] == []
    assert payload["tool_runs"][-2] == {
        "tool": "pytest",
        "status": "not_run",
        "command": [],
        "exit_code": None,
        "duration_ms": 0,
        "findings": 0,
        "applies": True,
        "reason": "--quick skips the tests",
    }
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"] == ["pytest did not run: --quick skips the tests"]


@needs_tools
def test_a_project_with_no_problems_ships(tmp_path: Path, run_doctor: RunDoctor) -> None:
    root = _shop(tmp_path / "shop", cart=FIXED_CART)

    rc, out, _ = run_doctor(root)

    assert rc == 0
    assert out.splitlines()[0].startswith(
        "shop: no problems found by ruff, ruff format, mypy and pytest (ran in "
    )
    assert "verdict: SHIP" in out


@needs_tools
def test_a_lint_problem_alone_fails_doctor_only_from_medium(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _shop(tmp_path / "shop", cart="import os\n\n\n" + FIXED_CART)

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert rc == 0
    assert payload["ok"] is True
    assert [item["code"] for item in payload["findings"]] == ["F401"]
    assert payload["verdict"]["decision"] == "REVIEW"

    rc, out, _ = run_doctor(root, "--quick", "--fail-on", "medium", "--format", "json")

    assert rc == 2
    assert json.loads(out)["verdict"]["decision"] == "NO_SHIP"


@needs_tools
def test_ruff_checks_a_flat_layout_package_too(tmp_path: Path, run_doctor: RunDoctor) -> None:
    """The package at the root next to tests/ (httpx, typer): ruff ran on `tests` only and
    doctor reported "ruff: passed" with an unused import in the package itself."""
    root = tmp_path / "shop"
    (root / "shop").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n\n[tool.ruff]\nline-length = 100\n',
        encoding="utf-8",
    )
    (root / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (root / "shop" / "cart.py").write_text("import os\n\n\n" + FIXED_CART, encoding="utf-8")
    (root / "tests" / "test_cart.py").write_text(TESTS, encoding="utf-8")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    lint = [
        (item["tool"], item["location"]["file"], item["location"]["line"], item["code"])
        for item in payload["findings"]
    ]
    assert lint == [("ruff", "shop/cart.py", 1, "F401")]
    assert payload["tool_runs"][0]["status"] == "failed"


@needs_tools
def test_ruff_format_leaves_out_the_markdown_a_pre_commit_hook_does_not_get(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    """pallets/click runs ruff from pre-commit (ruff-pre-commit v0.15.9, Python files only).
    ruff 0.17 on `.` also formats Markdown code blocks: 12 docs read as findings."""
    root = _shop(tmp_path / "shop", cart=FIXED_CART)
    (root / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        "    rev: v0.15.9\n"
        "    hooks:\n"
        "      - id: ruff-check\n"
        "      - id: ruff-format\n",
        encoding="utf-8",
    )
    unformatted = "x = {  'a':37,'b':42,\n'c':927}\n"
    (root / "README.md").write_text(f"# shop\n\n```python\n{unformatted}```\n", encoding="utf-8")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert [item for item in payload["findings"] if item["tool"] == "ruff format"] == []
    assert [(run["tool"], run["status"]) for run in payload["tool_runs"][:2]] == [
        ("ruff", "passed"),
        ("ruff format", "passed"),
    ]

    # The Python files are still checked, in every directory.
    (root / "scripts").mkdir()
    (root / "scripts" / "release.py").write_text(unformatted, encoding="utf-8")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert [(run["tool"], run["status"]) for run in payload["tool_runs"][:2]] == [
        ("ruff", "passed"),
        ("ruff format", "failed"),
    ]


@needs_tools
def test_a_file_ruff_format_would_change_is_a_finding_with_its_place(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    """ruff 0.16 and later print a diff for `format --check` (the locks pin 0.17.6). Doctor
    read it as nothing and reported one unreadable error with no file."""
    cart = FIXED_CART.replace("return len(items)", "return len( items )")
    root = _shop(tmp_path / "shop", cart=cart)

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "ruff format"]
    assert (run["status"], run["read_as"]) == ("failed", "json")
    assert "--output-format" in run["command"]
    assert [item for item in payload["findings"] if item["kind"] == "tool_error"] == []
    [finding] = [item for item in payload["findings"] if item["code"] == "format"]
    assert (finding["location"]["file"], finding["location"]["line"]) == ("src/shop/cart.py", 7)
    assert finding["fix"]["safe"] is True


@needs_tools
def test_a_syntax_error_is_one_high_finding_whose_verify_command_runs(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    """ruff 0.12 and later code a syntax error `invalid-syntax`. Doctor rated it medium, gave
    it `--select invalid-syntax` (a usage error in every ruff), and added an unreadable error
    from ruff format for the same file."""
    root = _shop(tmp_path / "shop", cart="def total(prices:\n")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    lint = [item for item in payload["findings"] if item["tool"] == "ruff"]
    assert [(item["code"], item["severity"], item["location"]["file"]) for item in lint] == [
        ("syntax-error", "high", "src/shop/cart.py")
    ]

    def exit_code(command: list[str]) -> int:
        return subprocess.run(command, cwd=root, capture_output=True, check=False).returncode

    verify = lint[0]["verify"]
    assert exit_code(verify) == 1  # fails now: the file does not parse
    (root / "src" / "shop" / "cart.py").write_text(FIXED_CART, encoding="utf-8")
    assert exit_code(verify) == 0


@needs_tools
def test_mypy_runs_as_the_repositorys_local_pre_commit_hook_runs_it(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    """fastapi/typer type-checks `typer` with a local hook, `entry: uv run mypy typer`. Doctor
    missed the hook, ran `mypy .` and reported 13 errors in docs_src/ and scripts/."""
    root = tmp_path / "typer"
    (root / "typer").mkdir(parents=True)
    (root / "docs_src" / "tutorial001").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "typer"\nversion = "0.1.0"\n\n[tool.mypy]\nstrict = true\n',
        encoding="utf-8",
    )
    (root / "typer" / "__init__.py").write_text(
        'def greet(name: str) -> str:\n    return f"hi {name}"\n', encoding="utf-8"
    )
    # A docs example that imports a sibling module by name: `mypy .` cannot find it.
    (root / "docs_src" / "tutorial001" / "main.py").write_text("import items\n", "utf-8")
    (root / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "-   repo: local\n"
        "    hooks:\n"
        "      - id: local-mypy\n"
        "        entry: uv run mypy typer\n"
        "        language: unsupported\n"
        "        pass_filenames: false\n",
        encoding="utf-8",
    )

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "mypy"]
    assert run["status"] == "passed"
    assert run["command"][-3:] == ["typer", "-O", "json"]
    assert [item for item in payload["findings"] if item["tool"] == "mypy"] == []


def test_ruff_before_0_13_formats_without_the_json_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ruff 0.12 and older reject `format --output-format`: doctor runs the check again
    without it and reads the `Would reformat:` lines."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    (tmp_path / "mod.py").write_text("x = 1\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], root: Path, timeout: int | None) -> doctor_tools._Result:
        calls.append(list(cmd))
        if "format" not in cmd:
            return doctor_tools._Result(0, "[]", "", 1)
        if "--output-format" in cmd:
            rejected = "error: unexpected argument '--output-format' found\n"
            return doctor_tools._Result(2, "", rejected, 1)
        return doctor_tools._Result(
            1, "Would reformat: mod.py\n1 file would be reformatted\n", "", 1
        )

    monkeypatch.setattr(doctor_tools, "_run", fake_run)

    report = run_tools(tmp_path, quick=True)

    [run] = [run for run in report.runs if run.tool == "ruff format"]
    assert (run.status, run.read_as) == ("failed", "text")
    assert "--output-format" not in run.command
    assert [item.file for item in report.findings if item.code == "format"] == ["mod.py"]
    assert [cmd[cmd.index("format") :] for cmd in calls if "format" in cmd] == [
        ["format", "--check", "--output-format", "json", "."],
        ["format", "--check", "."],
    ]


def test_a_project_doctor_cannot_check_is_not_called_healthy(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = tmp_path / "bare"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "bare"\nversion = "0"\n', "utf-8")

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 0
    # The secrets scan reads every project; finding no credential checks nothing about the code.
    assert [run["tool"] for run in payload["tool_runs"]][-1] == "secrets scan"
    assert all(
        run["status"] == "not_run" and run["applies"] is False for run in payload["tool_runs"][:-1]
    )
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert "no tool checked this project" in payload["verdict"]["reasons"][-1]


def _without(monkeypatch: pytest.MonkeyPatch, *tools: str) -> None:
    """Run doctor as if `tools` were not installed: `python -m <tool>` says so, as Python does."""
    real = doctor_tools._run

    def fake_run(cmd: list[str], root: Path, timeout: int | None) -> doctor_tools._Result:
        if len(cmd) > 2 and cmd[1] == "-m" and cmd[2] in tools:
            return doctor_tools._Result(1, "", f"{cmd[0]}: No module named {cmd[2]}\n", 1)
        return real(cmd, root, timeout)

    monkeypatch.setattr(doctor_tools, "_run", fake_run)


@needs_tools
def test_a_tool_the_project_uses_that_cannot_run_fails_doctor_as_gate_fast_does(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """psf/requests lints with ruff, which its dev environment does not install: gate fast
    exited 2 and doctor exited 0, though neither checked the code with ruff."""
    root = _shop(tmp_path / "shop", cart=FIXED_CART)
    _without(monkeypatch, "ruff")
    # No environment of the shop's own and none active (CI runs inside one, pre-commit inside
    # its own), so SDETKit's own interpreter is the one that ran ruff.
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("PRE_COMMIT", raising=False)

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert (rc, payload["ok"]) == (2, False)
    statuses = {run["tool"]: run["status"] for run in payload["tool_runs"]}
    assert statuses == {
        "ruff": "not_run",
        "ruff format": "not_run",
        "mypy": "passed",
        "pytest": "passed",
        "secrets scan": "passed",
    }
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert [reason.split(":")[0] for reason in payload["verdict"]["reasons"]] == [
        "ruff did not run",
        "ruff format did not run",
    ]
    [ruff] = [run for run in payload["tool_runs"] if run["tool"] == "ruff"]
    card = payload["next_action"]
    assert (card["decision"], card["classification"]) == ("NOT_RUN", "environment")
    # No .venv in the shop: SDETKit's own interpreter ran ruff, and the card says so. Nothing
    # in the shop declares ruff, so the command creates the environment and installs ruff in
    # it: the shop's own setup alone (`pip install -e .`) has no ruff and came back here.
    install = (
        "python -m venv .venv && .venv/bin/python -m pip install -e . && "
        ".venv/bin/python -m pip install ruff"
    )
    assert card["first_failure"] == (
        f"ruff did not run: ruff is not installed in SDETKit's own interpreter ({sys.executable}),"
        " which ran it because no environment of the project's own was found; create the "
        f"project's environment and install ruff in it: {install}"
    )
    assert ruff["next_command"] == f"{install} && python -m sdetkit doctor"
    assert card["next_command"] == ruff["next_command"]


@needs_tools
def test_problems_below_the_threshold_do_not_hide_a_tool_that_could_not_run(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _shop(tmp_path / "shop", cart="import os\n\n\n" + FIXED_CART)
    _without(monkeypatch, "mypy")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert (rc, payload["ok"]) == (2, False)
    assert [item["code"] for item in payload["findings"]] == ["F401"]
    verdict = payload["verdict"]
    assert verdict["decision"] == "NOT_RUN"
    assert [reason.split(":")[0] for reason in verdict["reasons"]] == [
        "mypy did not run",
        "pytest did not run",
        "1 problem below high severity",
    ]
    [mypy] = [run for run in payload["tool_runs"] if run["tool"] == "mypy"]
    assert verdict["next_action"] == mypy["next_command"]
    card = payload["next_action"]
    assert (card["decision"], card["next_command"]) == ("NOT_RUN", mypy["next_command"])


def test_one_command_sets_up_every_tool_that_could_not_run() -> None:
    """python-attrs/attrs: mypy is not installed and the tagless clone made pytest NOT_RUN. The
    verdict kept the first tool's command, which dropped the tag fetch the second one needed."""
    from sdetkit.doctor_tool_report import build_doctor_verdict, next_action_card

    rerun = "python -m sdetkit doctor"
    report = doctor_tools.ToolReport(
        runs=[
            doctor_tools.ToolRun(
                "mypy",
                doctor_tools.NOT_RUN,
                reason="mypy is not installed",
                next_command=f"uv sync --group mypy && {rerun}",
            ),
            doctor_tools.ToolRun(
                "pytest",
                doctor_tools.NOT_RUN,
                reason="the clone has no tags",
                next_command=f"git fetch --tags --unshallow && uv sync --reinstall-package attrs && {rerun}",
            ),
        ]
    )
    data: dict[str, object] = {}

    data["verdict"] = verdict = build_doctor_verdict(data, report, "high")

    merged = (
        f"git fetch --tags --unshallow && uv sync --group mypy --reinstall-package attrs && {rerun}"
    )
    assert (verdict["decision"], verdict["next_action"]) == ("NOT_RUN", merged)
    card = next_action_card(data, report)
    assert card is not None and card["next_command"] == merged


def test_a_tagless_uv_clone_fetches_the_tags_then_rebuilds_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.gates import project_env
    from sdetkit.gates.gate_config import GateConfig

    root = tmp_path / "attrs"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_version.py").write_text("def test_v():\n    pass\n")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "attrs"\ndynamic = ["version"]\n\n[tool.hatch.version]\nsource = "vcs"\n'
    )
    (root / "uv.lock").write_text("version = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    env = project_env.ProjectPython(
        str(root / ".venv/bin/python"), ".venv", frozenset(project_env.TOOLS)
    )
    monkeypatch.setattr(project_env, "installed_version", lambda executable, name: "0.1.dev1")
    failure = (
        "E   ValueError: invalid literal for int() with base 10: 'dev1'\n"
        "FAILED tests/test_version.py::test_v - ValueError: invalid literal\n"
    )
    monkeypatch.setattr(
        doctor_tools,
        "_run",
        lambda cmd, root, timeout, extra_env=None: doctor_tools._Result(1, failure, "", 1),
    )
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.pytest(env, GateConfig(), "uv sync && python -m sdetkit doctor", quick=False)

    [run] = runner.report.runs
    assert run.status == doctor_tools.NOT_RUN
    # uv does not rebuild the project when only the tags change: --reinstall-package does.
    assert run.next_command == (
        "git fetch --tags && uv sync --reinstall-package attrs && python -m sdetkit doctor"
    )


def test_a_project_whose_tools_could_not_run_is_not_said_to_have_none(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project has tests and configures ruff and mypy: the verdict listed each tool that
    did not run, then said the project had no tests and no ruff or mypy configuration."""
    root = _shop(tmp_path / "shop", cart=FIXED_CART)
    _without(monkeypatch, "ruff", "mypy")

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    assert [reason.split(":")[0] for reason in payload["verdict"]["reasons"]] == [
        "ruff did not run",
        "ruff format did not run",
        "mypy did not run",
        "pytest did not run",
    ]


def test_timeout_stops_a_tool_and_says_so(tmp_path: Path, run_doctor: RunDoctor) -> None:
    root = tmp_path / "slow"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "slow"\nversion = "0"\n', "utf-8")
    (root / "tests" / "test_slow.py").write_text(
        "import time\n\n\ndef test_slow():\n    time.sleep(120)\n", encoding="utf-8"
    )

    _, out, _ = run_doctor(root, "--timeout", "5", "--format", "json")

    [pytest_run] = [run for run in json.loads(out)["tool_runs"] if run["tool"] == "pytest"]
    assert pytest_run["status"] == "not_run"
    assert pytest_run["reason"] == "stopped after 5 seconds (--timeout)"


@pytest.mark.parametrize("value", ["0", "-1", "soon"])
def test_timeout_must_be_a_positive_number_of_seconds(value: str) -> None:
    with pytest.raises(SystemExit) as exc:
        doctor.main(["--timeout", value])

    assert exc.value.code == 2


@needs_tools
def test_a_tool_that_fails_without_readable_output_is_a_finding(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nline-length = "wide"\n', "utf-8")
    (tmp_path / "mod.py").write_text("x = 1\n", encoding="utf-8")

    report = run_tools(tmp_path)

    [ruff] = [run for run in report.runs if run.tool == "ruff"]
    assert ruff.status == "failed"
    assert ruff.read_as == "output"
    [error] = [
        item for item in report.findings if item.tool == "ruff" and item.id.startswith("ruff:")
    ]
    assert error.kind == "tool_error"
    assert "line-length" in "\n".join(error.output)


# The readers, on reports as the tools write them ------------------------------------------------


def test_read_mypy_reads_the_one_line_messages_of_mypy_before_json(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def f() -> int:\n    return x\n", encoding="utf-8")
    output = (
        'a.py:2:12: error: Name "x" is not defined  [name-defined]\n'
        'a.py:2:12: note: Did you mean "y"?\n'
        "Found 1 error in 1 file (checked 1 source file)\n"
    )

    [finding] = read_mypy(output, tmp_path, mypy=["mypy"]) or []

    assert (finding.file, finding.line, finding.column) == ("a.py", 2, 12)
    assert (finding.code, finding.symbol, finding.source_line) == ("name-defined", "f", "return x")
    assert finding.output == ('Name "x" is not defined', 'Did you mean "y"?')
    assert finding.fix == "define or import the name before it is used"
    assert finding.verify == ("mypy", "a.py")


def test_read_mypy_counts_json_columns_from_one_and_keeps_the_hint(tmp_path: Path) -> None:
    line = json.dumps(
        {
            "file": "a.py",
            "line": 1,
            "column": 0,
            "message": 'Library stubs not installed for "yaml"',
            "hint": 'Hint: "python3 -m pip install types-PyYAML"',
            "code": "import-untyped",
            "severity": "error",
        }
    )

    [finding] = read_mypy(line, tmp_path, mypy=["mypy"]) or []

    assert finding.column == 1
    assert finding.fix == 'Hint: "python3 -m pip install types-PyYAML"'


def test_output_in_another_format_reads_as_unreadable(tmp_path: Path) -> None:
    assert read_ruff("error: Failed to parse pyproject.toml", tmp_path, ruff=["ruff"]) is None
    assert read_mypy("mypy: can't read file 'x': No such file", tmp_path, mypy=["mypy"]) is None
    assert read_junit(tmp_path / "missing.xml", tmp_path, python=["python"]) is None


# ruff has coded a syntax error three ways: E999 (to 0.4), no code (0.5 to 0.11) and
# invalid-syntax (0.12 on). `--select invalid-syntax` is a usage error in every version.
@pytest.mark.parametrize("code", [None, "E999", "invalid-syntax"])
def test_read_ruff_reports_a_syntax_error_as_high(tmp_path: Path, code: str | None) -> None:
    item = {
        "code": code,
        "filename": str(tmp_path / "bad.py"),
        "location": {"row": 1, "column": 9},
        "message": "SyntaxError: Expected ')', found newline",
        "fix": None,
        "url": None,
    }

    [finding] = read_ruff(json.dumps([item]), tmp_path, ruff=["ruff"]) or []

    assert (finding.file, finding.severity, finding.code) == ("bad.py", "high", "syntax-error")
    assert finding.id == "ruff:bad.py:1:9:syntax"
    assert finding.fix.startswith("fix the syntax error")
    assert finding.verify == ("ruff", "check", "--no-fix", "bad.py")


def test_read_ruff_format_names_each_file(tmp_path: Path) -> None:
    output = "Would reformat: src/a.py\nWould reformat: tests/b.py\n2 files would be reformatted\n"

    findings = read_ruff_format(output, tmp_path, ruff=["ruff"])

    assert [item.file for item in findings] == ["src/a.py", "tests/b.py"]
    assert all(item.fix_safe for item in findings)
    assert findings[0].verify == ("ruff", "format", "--check", "src/a.py")


def test_read_ruff_format_reads_the_json_of_ruff_0_16_and_later(tmp_path: Path) -> None:
    """`ruff format --check --output-format json`, as ruff 0.17.6 writes it. Without the flag
    ruff 0.16 and later print a diff, which doctor read as nothing and reported as unreadable."""
    unformatted = {
        "cell": None,
        "code": "unformatted",
        "end_location": {"column": 5, "row": 2},
        "filename": str(tmp_path / "scripts" / "release.py"),
        "fix": {
            "applicability": "safe",
            "edits": [
                {
                    "content": '"a": 37, "b": 42, "c": ',
                    "end_location": {"column": 5, "row": 2},
                    "location": {"column": 6, "row": 1},
                }
            ],
            "message": None,
        },
        "location": {"column": 6, "row": 1},
        "message": "File would be reformatted",
        "name": "unformatted",
        "noqa_row": None,
        "severity": "error",
        "url": None,
    }
    # A file ruff cannot parse: ruff check reports it, so the format step does not again.
    syntax = {**unformatted, "code": "invalid-syntax", "name": "invalid-syntax", "fix": None}
    syntax["filename"] = str(tmp_path / "bad.py")

    [finding] = read_ruff_format(json.dumps([unformatted, syntax]), tmp_path, ruff=["ruff"])

    assert (finding.file, finding.line, finding.column) == ("scripts/release.py", 1, 6)
    assert (finding.kind, finding.code, finding.severity) == ("format", "format", "low")
    assert finding.id == "ruff-format:scripts/release.py"
    assert finding.fix_safe is True
    assert finding.verify == ("ruff", "format", "--check", "scripts/release.py")


EDGE_TESTS = """import pytest
from pkg.mod import count


class TestCount:
    def test_count(self):
        assert count([1, 2]) == 2


@pytest.mark.parametrize("n", [1, 2])
def test_param(n):
    assert n == 1


@pytest.fixture
def broken():
    raise RuntimeError("fixture exploded")


def test_uses_fixture(broken):
    pass
"""

# The report pytest 9 writes for EDGE_TESTS and a module that does not import, with
# `-o junit_family=xunit1 --tb=short`.
EDGE_JUNIT = """<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="pytest" errors="2" failures="2" skipped="0" tests="5">
<testcase classname="tests.test_edge.TestCount" name="test_count" file="tests\\test_edge.py" line="5"><failure message="NameError: name 'undefined_name' is not defined">tests\\test_edge.py:7: in test_count
    assert count([1, 2]) == 2
src\\pkg\\mod.py:2: in count
    return len(items) + undefined_name
E   NameError: name 'undefined_name' is not defined</failure></testcase>
<testcase classname="tests.test_edge" name="test_param[1]" file="tests\\test_edge.py" line="9" />
<testcase classname="tests.test_edge" name="test_param[2]" file="tests\\test_edge.py" line="9"><failure message="assert 2 == 1">tests\\test_edge.py:12: in test_param
    assert n == 1
E   assert 2 == 1</failure></testcase>
<testcase classname="tests.test_edge" name="test_uses_fixture" file="tests\\test_edge.py" line="19"><error message="failed on setup with &quot;RuntimeError: fixture exploded&quot;">tests\\test_edge.py:17: in broken
    raise RuntimeError("fixture exploded")
E   RuntimeError: fixture exploded</error></testcase>
<testcase classname="" name="tests.test_import" file="tests/test_import.py"><error message="collection failure">ImportError while importing test module 'tests/test_import.py'.
Traceback:
tests\\test_import.py:1: in &lt;module&gt;
    import not_a_module
E   ModuleNotFoundError: No module named 'not_a_module'</error></testcase>
</testsuite></testsuites>
"""


def test_read_junit_reads_classes_parameters_fixtures_and_collection_errors(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "tests" / "test_edge.py").write_text(EDGE_TESTS, encoding="utf-8")
    (tmp_path / "tests" / "test_import.py").write_text("import not_a_module\n", "utf-8")
    (tmp_path / "src" / "pkg" / "mod.py").write_text(
        "def count(items):\n    return len(items) + undefined_name\n", encoding="utf-8"
    )
    junit = tmp_path / "junit.xml"
    junit.write_text(EDGE_JUNIT, encoding="utf-8")

    result = read_junit(junit, tmp_path, python=["python"])

    assert result is not None
    assert result.counts == {"passed": 1, "failed": 4, "skipped": 0}
    found = {item.id: item for item in result.findings}
    assert sorted(found) == [
        "pytest:tests/test_edge.py::TestCount::test_count",
        "pytest:tests/test_edge.py::test_param[2]",
        "pytest:tests/test_edge.py::test_uses_fixture",
        "pytest:tests/test_import.py",
    ]
    raised = found["pytest:tests/test_edge.py::TestCount::test_count"]
    assert (raised.file, raised.line, raised.code) == ("tests/test_edge.py", 7, "NameError")
    assert raised.output[0] == "src/pkg/mod.py:2: in count"
    assert raised.fix == "fix the NameError raised at src/pkg/mod.py:2 in count()"
    assert raised.verify == ("python", "-m", "pytest", "tests/test_edge.py::TestCount::test_count")
    assert raised.comparison is None
    assert [item.text() for item in raised.called] == ["count() at src/pkg/mod.py:1"]
    param = found["pytest:tests/test_edge.py::test_param[2]"]
    assert param.comparison is not None
    assert param.comparison.text() == "expected 1, got 2"
    assert param.fix == "make the code give 1 instead of 2, or correct the expected value"
    fixture = found["pytest:tests/test_edge.py::test_uses_fixture"]
    assert (fixture.line, fixture.source_line) == (17, 'raise RuntimeError("fixture exploded")')
    collection = found["pytest:tests/test_import.py"]
    assert (collection.line, collection.code) == (1, "ModuleNotFoundError")
    assert collection.message == (
        "pytest could not collect tests/test_import.py: "
        "ModuleNotFoundError: No module named 'not_a_module'"
    )
    assert collection.verify == ("python", "-m", "pytest", "tests/test_import.py")
