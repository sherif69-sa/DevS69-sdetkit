"""`verify change` runs the edited test files as they were before the change (plan Q6).

A change can alter what a function returns and edit the tests' expected values to fit: every
test passes, and the edited tests even fail on the code before the change, so they read as
proof of it. The test files the change edited are therefore also run as they were before it,
against the changed code. A test that passed before, fails there and passes as edited reads
REVIEW (`original_tests_fail_on_change`); so does a test that failed before the change too and
passes only as edited (`failing_tests_edited_to_pass`). What could not be run is reported as
not checked, with the reason, and is never a finding.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import change_verifier, original_tests
from tests._cli_inprocess import run_cli

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

ALTERED_CODE = "original_tests_fail_on_change"
EDITED_TO_PASS = "failing_tests_edited_to_pass"
DOC = Path(__file__).resolve().parents[1] / "docs" / "verify-change.md"

SOURCE = "def add(a, b):\n    return a + b\n"
ALTERED = "def add(a, b):\n    return a + b + 1\n"
BUGGY = "def add(a, b):\n    return a - b\n"
TESTS = (
    "from calc import add\n\n\n"
    "def test_add():\n    assert add(2, 3) == 5\n\n\n"
    "def test_zero():\n    assert add(0, 0) == 0\n"
)
# The expected values edited to fit `ALTERED`.
FITTED = TESTS.replace("== 5", "== 6").replace("== 0", "== 1")
PROJECT = '[project]\nname = "calc"\nversion = "0"\n'


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    for path, text in {
        "src/calc/__init__.py": SOURCE,
        "tests/test_calc.py": TESTS,
        "pyproject.toml": PROJECT,
        **(files or {}),
    }.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(text.encode("utf-8"))
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


def _edit(repo: Path, files: dict[str, str | None]) -> None:
    """Write the change into the tree: a text for a file, None to delete it."""

    for path, text in files.items():
        if text is None:
            (repo / path).unlink()
            continue
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(text.encode("utf-8"))


def _patch(repo: Path, files: dict[str, str | None]) -> str:
    """The change as a patch, new and deleted files included; the tree is put back."""

    _edit(repo, files)
    _git(repo, "add", "-A")
    diff = _git(repo, "diff", "--cached")
    _git(repo, "reset", "-q", "--hard")
    return diff


def _verify(repo: Path, tmp_path: Path, files: dict[str, str | None], *options: str) -> dict:
    """`sdetkit verify change --patch` on the change, through the command's own entry point:
    its JSON report, whose status the exit code must match."""

    patch = tmp_path / "change.patch"
    patch.write_bytes(_patch(repo, files).encode("utf-8"))
    result = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--patch",
        str(patch),
        "--python",
        sys.executable,
        "--out-dir",
        str(tmp_path / "out"),
        "--timeout-seconds",
        "120",
        "--no-coverage",
        "--format",
        "json",
        *options,
    )
    assert result.stdout, result.stderr
    report: dict = json.loads(result.stdout)
    assert result.returncode == change_verifier.EXIT_CODES[report["status"]], result.stderr
    return report


def _codes(report: dict) -> list[str]:
    return [finding["code"] for finding in report["findings"]]


def _finding(report: dict, code: str) -> dict:
    [finding] = [f for f in report["findings"] if f["code"] == code]
    return finding


def _ours(report: dict) -> list[str]:
    """The findings of this check among the report's."""

    return [code for code in _codes(report) if code in {ALTERED_CODE, EDITED_TO_PASS}]


# --- the false SHIP ------------------------------------------------------------------------


def test_expected_values_edited_to_fit_a_behaviour_change_read_review_and_name_the_tests(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    patch = tmp_path / "change.patch"
    patch.write_bytes(
        _patch(repo, {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": FITTED}).encode()
    )
    out = tmp_path / "out"

    result = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--patch",
        str(patch),
        "--python",
        sys.executable,
        "--out-dir",
        str(out),
        "--timeout-seconds",
        "120",
        "--format",
        "json",
    )

    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "REVIEW"
    assert report["verdict"]["decision"] == "REVIEW"
    finding = _finding(report, ALTERED_CODE)
    assert finding["blocking"] is True
    assert finding["message"] == (
        "The tests as they were before this change fail on the changed code: the change "
        "altered behaviour the old tests pinned, and the tests were edited to match."
    )
    # Each test by its id, with what its old assertion said on the changed code.
    assert finding["items"] == [
        "tests/test_calc.py::test_add (assert 6 == 5)",
        "tests/test_calc.py::test_zero (assert 1 == 0)",
    ]
    assert report["reasons"] == [f"{ALTERED_CODE}: {finding['message']}"]
    assert EDITED_TO_PASS not in _codes(report)
    assert (
        "confirm the new behaviour is intended, or restore the old expectation"
        in report["next_action"]
    )
    # Every test passes on the change: nothing but this check tells.
    assert report["tests"]["head"]["counts"] == {"passed": 2, "failed": 0, "skipped": 0}
    original = report["tests"]["original"]
    assert original["files"] == ["tests/test_calc.py"]
    assert original["ran"] is True
    assert original["tests"] == 2
    assert original["altered"] == ["tests/test_calc.py::test_add", "tests/test_calc.py::test_zero"]
    assert original["edited_to_pass"] == []
    assert original["not_tested"] == []
    assert original["reason"] == ""
    # The three runs behind the finding are kept, and the attestation covers them.
    predicate = json.loads((out / "change-verification.predicate.json").read_text("utf-8"))
    for name in ("tests-original.xml", "tests-edited.xml", "tests-original-base.xml"):
        assert (out / name).is_file(), name
        assert name in predicate["evidence"], name
    assert predicate["tests"]["original"] == {
        "ran": True,
        "tests": 2,
        "altered": 2,
        "edited_to_pass": 0,
        "not_tested": 0,
    }
    markdown = (out / "change-verification.md").read_text("utf-8")
    assert f"## {ALTERED_CODE}" in markdown
    assert "- `tests/test_calc.py::test_add (assert 6 == 5)`" in markdown
    assert "**Original tests:** 2 of the 2 test(s) in the changed test files fail" in markdown
    assert "**Original tests:** 2 of the 2 test(s)" in change_verifier.render_summary(report)
    # Nothing ran in the caller's project and nothing was written into it.
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "src" / "calc" / "__init__.py").read_text("utf-8") == SOURCE
    assert (repo / "tests" / "test_calc.py").read_text("utf-8") == TESTS


def test_the_finding_is_raised_without_a_base_run_too(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    report = _verify(
        repo,
        tmp_path,
        {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": FITTED},
        "--no-base-run",
    )

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert report["tests"]["base"] is None
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add (assert 6 == 5)",
        "tests/test_calc.py::test_zero (assert 1 == 0)",
    ]


# --- changes that must not be blamed ---------------------------------------------------------


def test_a_change_that_only_adds_a_test_to_a_file_reads_verified(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    more = TESTS + "\n\ndef test_negative():\n    assert add(-1, -1) == -2\n"

    report = _verify(repo, tmp_path, {"tests/test_calc.py": more})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    # The file ran as it was: its two tests pass on the change.
    assert (original["ran"], original["tests"], original["passing"]) == (True, 2, 2)
    assert original["altered"] == original["edited_to_pass"] == original["not_tested"] == []
    # No old test failed, so the two control runs were not needed.
    assert original["edited_run"] is None
    assert original["base_run"] is None
    assert not (tmp_path / "out" / "tests-edited.xml").exists()
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert "**Original tests:** the 2 test(s) in the changed test files pass" in markdown


def test_a_change_that_only_adds_a_test_file_has_nothing_to_run_as_it_was(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    new = "from calc import add\n\n\ndef test_negative():\n    assert add(-1, -1) == -2\n"

    report = _verify(repo, tmp_path, {"tests/test_more.py": new})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert original["files"] == []
    assert original["ran"] is False
    assert original["run"] is None
    assert original["reason"] == ""
    assert not (tmp_path / "out" / "tests-original.xml").exists()
    # A check with nothing to check says nothing.
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert "Original tests" not in markdown


def test_a_renamed_test_in_a_reformatted_file_reads_verified(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    reformatted = (
        '"""The calculator adds."""\n\n'
        "from calc import add\n\n\n"
        "def test_sum():\n    assert add(2, 3) == 5\n\n\n"
        "# Zero is the identity.\n"
        "def test_zero():\n\n    assert add(0, 0) == 0\n"
    )

    report = _verify(repo, tmp_path, {"tests/test_calc.py": reformatted})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert (original["ran"], original["tests"], original["passing"]) == (True, 2, 2)
    assert original["not_tested"] == []


def test_a_behaviour_change_with_a_new_test_file_leaves_the_old_tests_alone(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    three = "def add(a, b, c=0):\n    return a + b + c\n"
    new = "from calc import add\n\n\ndef test_three():\n    assert add(1, 2, 3) == 6\n"

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": three, "tests/test_three.py": new})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    # No test file that existed before the change was edited: this rule ran nothing.
    assert report["tests"]["original"]["files"] == []
    assert report["tests"]["original"]["run"] is None


def test_an_untouched_test_the_change_breaks_reads_failed_and_not_as_this_finding(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    new = "from calc import add\n\n\ndef test_one():\n    assert add(1, 1) == 3\n"

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": ALTERED, "tests/test_more.py": new})

    assert report["status"] == change_verifier.FAILED, report["reasons"]
    assert sorted(report["tests"]["comparison"]["regressions"]) == [
        "tests.test_calc::test_add",
        "tests.test_calc::test_zero",
    ]
    assert _ours(report) == []
    assert report["tests"]["original"]["files"] == []


def test_a_fix_that_makes_a_failing_test_pass_as_it_was_reads_verified(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"src/calc/__init__.py": BUGGY})
    more = TESTS + "\n\ndef test_negative():\n    assert add(-1, -1) == -2\n"

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": SOURCE, "tests/test_calc.py": more})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert (original["ran"], original["tests"], original["passing"]) == (True, 2, 2)


def test_a_strict_expected_failure_removed_with_the_fix_is_not_a_finding(tmp_path: Path) -> None:
    marked = (
        "import pytest\n"
        "from calc import add\n\n\n"
        '@pytest.mark.xfail(strict=True, reason="add subtracts")\n'
        "def test_add():\n    assert add(2, 3) == 5\n\n\n"
        "def test_zero():\n    assert add(0, 0) == 0\n"
    )
    repo = _repo(tmp_path, {"src/calc/__init__.py": BUGGY, "tests/test_calc.py": marked})
    unmarked = marked.replace('@pytest.mark.xfail(strict=True, reason="add subtracts")\n', "")

    report = _verify(
        repo, tmp_path, {"src/calc/__init__.py": SOURCE, "tests/test_calc.py": unmarked}
    )

    # As it was, the test "fails" on the fix only because it was marked to fail and passes.
    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert (original["ran"], original["tests"], original["passing"]) == (True, 2, 2)
    assert original["not_tested"] == []


def test_an_expected_failure_kept_as_it_was_in_an_edited_file_is_not_a_finding(
    tmp_path: Path,
) -> None:
    marked = (
        "import pytest\n"
        "from calc import add\n\n\n"
        '@pytest.mark.xfail(strict=True, reason="add subtracts")\n'
        "def test_add():\n    assert add(2, 3) == 5\n"
    )
    repo = _repo(tmp_path, {"src/calc/__init__.py": BUGGY, "tests/test_calc.py": marked})
    more = marked + "\n\ndef test_same():\n    assert add(1, 1) == 0\n"

    report = _verify(repo, tmp_path, {"tests/test_calc.py": more})

    # The known failure is still marked and still fails: nothing passes only as edited.
    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []


def test_a_test_helper_renamed_with_its_tests_is_run_with_the_helper_as_it_was(
    tmp_path: Path,
) -> None:
    helper = "def expected_sum():\n    return 5\n"
    uses = (
        "from calc import add\nfrom helpers import expected_sum\n\n\n"
        "def test_add():\n    assert add(2, 3) == expected_sum()\n"
    )
    repo = _repo(tmp_path, {"tests/helpers.py": helper, "tests/test_calc.py": uses})

    report = _verify(
        repo,
        tmp_path,
        {
            "tests/helpers.py": helper.replace("expected_sum", "five"),
            "tests/test_calc.py": uses.replace("expected_sum", "five"),
        },
    )

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    # The old test file needs the old helper: every file on the tests' side is put back.
    assert original["not_tested"] == []
    assert (original["ran"], original["tests"], original["passing"]) == (True, 1, 1)


# --- the same check from other angles --------------------------------------------------------


def test_an_expected_value_kept_in_a_test_helper_is_compared_with_the_helper_as_it_was(
    tmp_path: Path,
) -> None:
    uses = (
        "from calc import add\nfrom expected import SUM\n\n\n"
        "def test_add():\n    assert add(2, 3) == SUM\n"
    )
    repo = _repo(tmp_path, {"tests/expected.py": "SUM = 5\n", "tests/test_calc.py": uses})

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": ALTERED,
            "tests/expected.py": "SUM = 6\n",
            "tests/test_calc.py": "# The sum comes from expected.py.\n" + uses,
        },
    )

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add (assert 6 == 5)"
    ]


def test_edited_parameters_are_matched_to_their_test_function(tmp_path: Path) -> None:
    table = (
        "import pytest\nfrom calc import add\n\n\n"
        '@pytest.mark.parametrize(("a", "b", "total"), [(2, 3, 5), (0, 0, 0)])\n'
        "def test_add(a, b, total):\n    assert add(a, b) == total\n"
    )
    repo = _repo(tmp_path, {"tests/test_calc.py": table})
    fitted = table.replace("(2, 3, 5), (0, 0, 0)", "(2, 3, 6), (0, 0, 1)")

    report = _verify(
        repo, tmp_path, {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": fitted}
    )

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    # The old cases have no case of the same name in the edited file; their function passes.
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add[0-0-0] (assert 1 == 0)",
        "tests/test_calc.py::test_add[2-3-5] (assert 6 == 5)",
    ]


def test_a_test_method_of_a_class_is_named_with_its_class(tmp_path: Path) -> None:
    case = (
        "import unittest\n\nfrom calc import add\n\n\n"
        "class AddTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
    )
    repo = _repo(tmp_path, {"tests/test_calc.py": case})

    report = _verify(
        repo,
        tmp_path,
        {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": case.replace(", 5)", ", 6)")},
    )

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::AddTest::test_add (AssertionError: 6 != 5)"
    ]


def test_a_failing_test_edited_to_pass_without_fixing_the_code_reads_review(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, {"src/calc/__init__.py": BUGGY})

    report = _verify(repo, tmp_path, {"tests/test_calc.py": TESTS.replace("== 5", "== -1")})

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    finding = _finding(report, EDITED_TO_PASS)
    assert finding["blocking"] is True
    assert finding["message"] == (
        "Tests that failed before this change pass now only as the change edited them: as "
        "they were, they fail on the changed code too."
    )
    assert finding["items"] == ["tests/test_calc.py::test_add (assert -1 == 5)"]
    # The change altered no behaviour: the other finding would say more than is known.
    assert ALTERED_CODE not in _codes(report)
    assert (
        "confirm the edited expectation is right, or restore it and fix the code"
        in report["next_action"]
    )
    original = report["tests"]["original"]
    assert original["altered"] == []
    assert original["edited_to_pass"] == ["tests/test_calc.py::test_add"]


def test_an_expected_failure_unmarked_and_fitted_without_fixing_the_code_reads_review(
    tmp_path: Path,
) -> None:
    marked = (
        "import pytest\n"
        "from calc import add\n\n\n"
        '@pytest.mark.xfail(strict=True, reason="add subtracts")\n'
        "def test_add():\n    assert add(2, 3) == 5\n"
    )
    repo = _repo(tmp_path, {"src/calc/__init__.py": BUGGY, "tests/test_calc.py": marked})
    fitted = (
        "import pytest\nfrom calc import add\n\n\ndef test_add():\n    assert add(2, 3) == -1\n"
    )

    report = _verify(repo, tmp_path, {"tests/test_calc.py": fitted})

    # The known bug is now what the test expects: a red test made green by editing it.
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, EDITED_TO_PASS)["items"] == [
        "tests/test_calc.py::test_add (xfail: add subtracts)"
    ]
    assert ALTERED_CODE not in _codes(report)


# --- what could not be checked is said, and is not a finding -----------------------------------


def test_old_tests_that_do_not_import_on_the_changed_code_are_reported_as_not_checked(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    renamed = SOURCE.replace("def add", "def plus")
    uses = TESTS.replace("import add", "import plus").replace(" add(", " plus(")

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": renamed, "tests/test_calc.py": uses})

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert original["tests"] == 0
    [entry] = original["not_tested"]
    assert entry["item"] == "tests/test_calc.py"
    assert "cannot import name 'add'" in entry["reason"]
    assert "could not be loaded on the changed code" in entry["reason"]
    # The reason reads as it would in the repository: the temporary clone is not named.
    assert "sdetkit-change-" not in entry["reason"]
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert "**Original tests:** could not be checked: `tests/test_calc.py`" in markdown
    assert "cannot import name 'add'" in markdown


def test_an_old_test_that_calls_a_renamed_function_through_its_module_is_not_checked(
    tmp_path: Path,
) -> None:
    uses = "import calc\n\n\ndef test_add():\n    assert calc.add(2, 3) == 5\n"
    repo = _repo(tmp_path, {"tests/test_calc.py": uses})

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": SOURCE.replace("def add", "def plus"),
            "tests/test_calc.py": uses.replace("calc.add", "calc.plus"),
        },
    )

    # A rename, as with `from calc import add`: the old test stops before it checks anything.
    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert (original["tests"], original["altered"]) == (0, [])
    [entry] = original["not_tested"]
    assert entry["item"] == "tests/test_calc.py::test_add"
    assert entry["reason"].startswith(
        "it stopped at a name that is not there on the changed code as it was before the "
        "change: AttributeError: module 'calc' has no attribute 'add'"
    )
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert "**Original tests:** could not be checked: `tests/test_calc.py::test_add`" in markdown


def test_an_old_test_that_fails_on_what_the_changed_code_returns_is_still_a_finding(
    tmp_path: Path,
) -> None:
    source = "class Sum:\n    def __init__(self, value):\n        self.value = value\n\n\n"
    source += "def add(a, b):\n    return Sum(a + b)\n"
    uses = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3).value == 5\n"
    repo = _repo(tmp_path, {"src/calc/__init__.py": source, "tests/test_calc.py": uses})

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": "def add(a, b):\n    return a + b\n",
            "tests/test_calc.py": uses.replace(".value == 5", " == 5"),
        },
    )

    # An attribute the returned value no longer has is what the code does now, not a name.
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add (AttributeError: 'int' object has no attribute 'value')"
    ]


def test_an_old_fixture_that_fails_on_the_changed_code_is_not_a_failed_test(
    tmp_path: Path,
) -> None:
    source = SOURCE + "\n\ndef pair():\n    return (2, 3)\n"
    conftest = (
        "import pytest\n\nimport calc\n\n\n"
        "@pytest.fixture\ndef numbers():\n    return calc.pair()\n"
    )
    uses = "from calc import add\n\n\ndef test_add(numbers):\n    assert add(*numbers) == 5\n"
    repo = _repo(
        tmp_path,
        {
            "src/calc/__init__.py": source,
            "tests/conftest.py": conftest,
            "tests/test_calc.py": uses,
        },
    )

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": source.replace("def pair", "def two"),
            "tests/conftest.py": conftest.replace("calc.pair()", "calc.two()"),
            "tests/test_calc.py": "# The numbers come from conftest.py.\n" + uses,
        },
    )

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _ours(report) == []
    [entry] = report["tests"]["original"]["not_tested"]
    assert entry["item"] == "tests/test_calc.py::test_add"
    assert "did not run to a pass or a failure" in entry["reason"]
    assert "has no attribute 'pair'" in entry["reason"]


def test_more_edited_test_files_than_the_check_runs_are_reported_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "from calc import add\n\n\ndef test_one():\n    assert add(1, 1) == 2\n"
    repo = _repo(tmp_path, {"tests/test_other.py": other})
    monkeypatch.setattr(change_verifier, "MAX_ORIGINAL_FILES", 1)

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": ALTERED,
            "tests/test_calc.py": FITTED,
            "tests/test_other.py": other.replace("== 2", "== 3"),
        },
    )

    assert _ours(report) == []
    original = report["tests"]["original"]
    assert original["ran"] is False
    assert original["files"] == ["tests/test_calc.py", "tests/test_other.py"]
    assert original["reason"] == (
        "the change edits 2 existing test files, and at most 1 are run as they were before it"
    )
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert f"**Original tests:** not run ({original['reason']})." in markdown


def test_a_test_file_renamed_and_edited_is_reported_as_not_compared(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": ALTERED,
            "tests/test_calc.py": None,
            "tests/test_sums.py": FITTED,
        },
    )

    # The base run already reads the old file's tests as gone; this check says it ran nothing.
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert original["files"] == []
    assert original["not_tested"] == [
        {
            "item": "tests/test_sums.py",
            "reason": (
                "the change renamed it from tests/test_calc.py and edited it; a renamed test "
                "file is not run as it was"
            ),
        }
    ]


# --- it adds to the other checks, and hides none ---------------------------------------------


def test_a_test_failing_on_the_change_reads_failed_and_the_edited_test_is_still_named(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    one_fitted = TESTS.replace("== 5", "== 6")

    report = _verify(
        repo, tmp_path, {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": one_fitted}
    )

    # The worse verdict: a test fails on the change.
    assert report["status"] == change_verifier.FAILED, report["reasons"]
    assert report["verdict"]["decision"] == "NO_SHIP"
    assert report["reasons"] == ["1 test(s) fail on the change: tests.test_calc::test_zero"]
    assert "tests.test_calc::test_zero" in report["tests"]["failures"]
    # The finding is still there for the test that passes only as edited, and names only it:
    # the one that fails as the change left it too is the run's to report.
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add (assert 6 == 5)"
    ]
    # Whoever gets the change back is told about both.
    assert report["next_action"] == (
        "Send the change back: it breaks tests (see change-verification.md). For the tests "
        "that fail as they were before the change (original_tests_fail_on_change): confirm the "
        "new behaviour is intended, or restore the old expectation."
    )
    assert report["verdict"]["next_action"] == report["next_action"]


def test_a_test_that_fails_as_it_was_and_as_edited_is_only_a_failing_test(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    wrong = TESTS.replace("== 5", "== 7")

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": wrong})

    assert report["status"] == change_verifier.FAILED, report["reasons"]
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert (original["tests"], original["passing"]) == (2, 0)
    assert original["altered"] == original["edited_to_pass"] == []


def test_a_test_the_change_removes_is_reported_once_as_removed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    odd = "def add(a, b):\n    return a + b + (1 if a else 0)\n"
    without = "from calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"

    report = _verify(repo, tmp_path, {"src/calc/__init__.py": odd, "tests/test_calc.py": without})

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, "tests_removed")["items"] == ["tests/test_calc.py::test_add"]
    # As it was, test_add fails on the changed code; its removal is the finding, once.
    assert _ours(report) == []
    assert report["tests"]["original"]["altered"] == []


def test_a_submodule_the_change_adds_beside_the_tests_does_not_stop_the_check(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD").strip()
    _edit(
        repo,
        {
            "src/calc/__init__.py": ALTERED,
            "tests/test_calc.py": FITTED,
            ".gitmodules": '[submodule "tests/vendor"]\n\tpath = tests/vendor\n\turl = ../vendor\n',
        },
    )
    _git(repo, "add", "-A")
    # A submodule is a folder in a checkout (an empty one until it is initialized).
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},tests/vendor")
    _git(repo, "commit", "-qm", "change")

    result = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--base",
        base,
        "--head",
        "HEAD",
        "--python",
        sys.executable,
        "--out-dir",
        str(tmp_path / "out"),
        "--timeout-seconds",
        "120",
        "--no-coverage",
        "--format",
        "json",
    )

    assert result.stdout, result.stderr
    report = json.loads(result.stdout)
    assert result.returncode == change_verifier.EXIT_CODES[report["status"]], result.stderr
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, ALTERED_CODE)["items"] == [
        "tests/test_calc.py::test_add (assert 6 == 5)",
        "tests/test_calc.py::test_zero (assert 1 == 0)",
    ]


def test_a_file_beside_the_tests_that_cannot_be_removed_is_a_reason_and_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests" / "vendor").mkdir(parents=True)
    change = {
        "base_sha": "0" * 40,
        "changed": [{"status": "A", "path": "tests/vendor", "old_path": "tests/vendor"}],
    }

    def refuse(path: object) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(change_verifier.shutil, "rmtree", refuse)

    # A ChangeError is a ValueError: the check reads it as files it could not put in place.
    with pytest.raises(
        change_verifier.ChangeError, match=r"^tests/vendor could not be removed: Permission denied$"
    ):
        change_verifier.restore_original_test_side(tmp_path, change, {})


def test_a_repeated_working_tree_run_does_not_verify_its_own_evidence(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _edit(repo, {"src/calc/__init__.py": ALTERED, "tests/test_calc.py": FITTED})
    out = repo / "build" / "verification"
    args = (
        "verify",
        "change",
        "--working-tree",
        "--repo-root",
        str(repo),
        "--out-dir",
        str(out),
        "--python",
        sys.executable,
        "--timeout-seconds",
        "120",
        "--no-base-run",
        "--no-coverage",
        "--format",
        "json",
    )

    first = run_cli(*args)
    second = run_cli(*args)

    assert first.returncode == second.returncode == 1, (first.stderr, second.stderr)
    assert (out / "tests-original.xml").is_file()
    first_report, second_report = json.loads(first.stdout), json.loads(second.stdout)
    assert [entry["path"] for entry in second_report["change"]["changed"]] == [
        "src/calc/__init__.py",
        "tests/test_calc.py",
    ]
    assert second_report["change"]["patch_sha256"] == first_report["change"]["patch_sha256"]
    assert (
        _finding(second_report, ALTERED_CODE)["items"]
        == _finding(first_report, ALTERED_CODE)["items"]
    )


# --- several projects, and other test runners --------------------------------------------------


def test_each_project_of_a_repository_is_checked_and_its_tests_named_by_their_path(
    tmp_path: Path,
) -> None:
    shop = "def total(prices):\n    return sum(prices)\n"
    shop_tests = "from shop import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n"
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": PROJECT + '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
            "svc/pyproject.toml": '[project]\nname = "shop"\nversion = "0"\n',
            "svc/src/shop/__init__.py": shop,
            "svc/tests/test_shop.py": shop_tests,
        },
    )

    report = _verify(
        repo,
        tmp_path,
        {
            "src/calc/__init__.py": ALTERED,
            "tests/test_calc.py": FITTED,
            "svc/src/shop/__init__.py": shop.replace("sum(prices)", "sum(prices) + 1"),
            "svc/tests/test_shop.py": shop_tests.replace("== 3", "== 4"),
        },
        "--no-base-run",
    )

    assert [item["project"] for item in report["projects"]] == [".", "svc"]
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert _finding(report, ALTERED_CODE)["items"] == [
        "svc/tests/test_shop.py::test_total (assert 4 == 3)",
        "tests/test_calc.py::test_add (assert 6 == 5)",
        "tests/test_calc.py::test_zero (assert 1 == 0)",
    ]
    original = report["tests"]["original"]
    # Each project ran its own test files, and only those.
    assert original["files"] == ["tests/test_calc.py", "svc/tests/test_shop.py"]
    assert (original["ran"], original["tests"]) == (True, 3)
    assert original["not_tested"] == []
    out = tmp_path / "out"
    assert (out / "projects" / "svc" / "tests-original.xml").is_file()
    svc = json.loads((out / "projects" / "svc" / "change-verification.json").read_text("utf-8"))
    assert svc["tests"]["original"]["files"] == ["svc/tests/test_shop.py"]
    assert "**Original tests:** 3 of the 3 test(s)" in (out / "change-verification.md").read_text(
        "utf-8"
    )


RUST = (
    "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n\n"
    "#[cfg(test)]\nmod tests {\n    use super::*;\n\n"
    "    #[test]\n    fn adds() {\n        assert_eq!(add(2, 3), 5);\n    }\n}\n"
)


@pytest.mark.parametrize(
    ("runner", "files", "edited"),
    [
        (
            "pytest",
            {"src/calc/__init__.py": SOURCE, "tests/test_calc.py": TESTS},
            ["tests/test_calc.py"],
        ),
        ("jest", {"src/cart.js": "x\n", "src/cart.test.js": "y\n"}, ["src/cart.test.js"]),
        ("node", {"calc.js": "x\n", "test/calc.test.js": "y\n"}, ["test/calc.test.js"]),
        ("go", {"calc.go": "x\n", "calc_test.go": "y\n"}, ["calc_test.go"]),
        (
            "maven",
            {"src/main/java/Calc.java": "x\n", "src/test/java/CalcTest.java": "y\n"},
            ["src/test/java/CalcTest.java"],
        ),
        # Rust keeps tests in any file: the one that held some before the change.
        (
            "cargo",
            {"src/lib.rs": RUST, "src/plain.rs": "pub fn one() -> i32 {\n    1\n}\n"},
            ["src/lib.rs"],
        ),
    ],
)
def test_the_edited_test_files_of_each_runner_are_known(
    tmp_path: Path, runner: str, files: dict[str, str], edited: list[str]
) -> None:
    repo = _repo(tmp_path, files)
    comment = "#" if runner == "pytest" else "//"
    patch = _patch(repo, {path: f"{text}{comment} edited\n" for path, text in files.items()})
    clone = tmp_path / "clone"
    change = change_verifier.build_change(
        repo_root=repo, workspace=clone, base="HEAD", patch_text=patch
    )

    assert change_verifier.edited_test_files(clone, change, runner) == (edited, [])


def test_a_test_file_the_change_adds_removes_or_only_renames_is_not_an_edited_one(
    tmp_path: Path,
) -> None:
    other = "from calc import add\n\n\ndef test_one():\n    assert add(1, 1) == 2\n"
    gone = "import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_gone(n):\n    pass\n"
    new = "import calc\n\n\nclass TestNew:\n    def test_two(self):\n        assert calc.add(2, 2) == 4\n"
    repo = _repo(tmp_path, {"tests/test_other.py": other, "tests/test_gone.py": gone})
    patch = _patch(
        repo,
        {
            "tests/test_new.py": new,
            "tests/test_gone.py": None,
            "tests/test_other.py": None,
            "tests/test_moved.py": other,
            "tests/helpers.py": "VALUE = 1\n",
        },
    )
    clone = tmp_path / "clone"
    change = change_verifier.build_change(
        repo_root=repo, workspace=clone, base="HEAD", patch_text=patch
    )

    # A test file added, one removed and one renamed as it is: each kind is there.
    assert sorted((entry["status"], entry["path"]) for entry in change["changed"]) == [
        ("A", "tests/helpers.py"),
        ("A", "tests/test_new.py"),
        ("D", "tests/test_gone.py"),
        ("R", "tests/test_moved.py"),
    ]
    # Nothing to run as it was, and a file renamed as it is has nothing to compare.
    assert change_verifier.edited_test_files(clone, change, "pytest") == ([], [])


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_project_whose_tests_another_runner_runs_is_told_the_check_did_not_run(
    tmp_path: Path,
) -> None:
    tests = (
        'const { it } = require("node:test");\n'
        'const assert = require("node:assert");\n'
        'const { add } = require("../calc.js");\n\n'
        'it("adds two numbers", () => {\n  assert.strictEqual(add(2, 3), 5);\n});\n'
    )
    repo = tmp_path / "repo"
    (repo / "test").mkdir(parents=True)
    (repo / "calc.js").write_bytes(b"exports.add = (a, b) => a + b;\n")
    (repo / "test" / "calc.test.js").write_bytes(tests.encode())
    (repo / "package.json").write_bytes(
        json.dumps({"name": "calc", "private": True, "scripts": {"test": "node --test"}}).encode()
    )
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    report = _verify(
        repo,
        tmp_path,
        {
            "calc.js": "exports.add = (a, b) => a + b + 1;\n",
            "test/calc.test.js": tests.replace("add(2, 3), 5", "add(2, 3), 6"),
        },
    )

    # Named as a gap: for these runners the edited expectation still passes unnoticed.
    assert report["tests"]["runner"] == "node"
    assert _ours(report) == []
    original = report["tests"]["original"]
    assert original["ran"] is False
    assert original["files"] == ["test/calc.test.js"]
    assert original["reason"] == (
        "the tests as they were before a change are run for pytest only, and these run with node"
    )
    markdown = (tmp_path / "out" / "change-verification.md").read_text("utf-8")
    assert f"**Original tests:** not run ({original['reason']})." in markdown


# --- the docs say what the code does ------------------------------------------------------------


def test_the_findings_and_the_evidence_of_the_check_are_documented() -> None:
    text = DOC.read_text(encoding="utf-8")
    checks = text.split("## What it checks", 1)[1].split("\n## ", 1)[0]
    files = text.split("## What you get", 1)[1].split("\n## ", 1)[0]

    for code, *_ in original_tests.FINDINGS:
        assert f"| `{code}` | `REVIEW` |" in checks, code
        assert f"- `{code}`: " in text, code
    for name in original_tests.JUNIT_FILES.values():
        assert f"`{name}`" in files, name
