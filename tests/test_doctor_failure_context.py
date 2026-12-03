"""A failing test's finding says what it expected and got, and which project code its line calls.

`comparison` reads the assertion from the test file and the values pytest printed for it;
`called_functions` follows the test file's imports to the definitions in the project. Both
leave out what they cannot settle from the files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import doctor
from sdetkit.doctor_tools import NO_TOOLS_ENV
from sdetkit.failure_context import called_functions, comparison
from sdetkit.findings import CalledFunction, clear_caches


@pytest.fixture(autouse=True)
def _fresh_files() -> None:
    # The readers cache parsed files by path; each test writes its own.
    clear_caches()


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _test_file(root: Path, body: str) -> Path:
    return _write(root, {"tests/test_x.py": body})


# --- comparison -------------------------------------------------------------------------------


def test_comparison_names_the_expected_literal_and_the_call_behind_the_value(
    tmp_path: Path,
) -> None:
    root = _test_file(tmp_path, "def test_a():\n    assert total([100.0], discount=0.10) == 90.0\n")
    e_lines = ["assert 99.0 == 90.0", "+  where 99.0 = total([100.0], discount=0.1)"]

    found = comparison(root, "tests/test_x.py", 2, e_lines)

    assert found is not None
    assert found.text() == "expected 90.0, got 99.0 from total([100.0], discount=0.1)"
    assert found.restates == tuple(e_lines)
    assert found.as_dict() == {
        "expected": "90.0",
        "got": "99.0",
        "from": "total([100.0], discount=0.1)",
    }


def test_comparison_reads_the_expected_value_on_either_side(tmp_path: Path) -> None:
    root = _test_file(tmp_path, "def test_a():\n    assert 30.0 == total(make())\n")
    e_lines = [
        "assert 30.0 == 31.0",
        "+  where 31.0 = total([10.0, 20.0])",
        "+    where [10.0, 20.0] = make()",
    ]

    found = comparison(root, "tests/test_x.py", 2, e_lines)

    assert found is not None
    assert found.text() == "expected 30.0, got 31.0 from total([10.0, 20.0])"
    # The line naming an argument's value is not said again, so it stays in the report.
    assert "+    where [10.0, 20.0] = make()" not in found.restates


def test_comparison_reads_approx_and_drops_its_obtained_and_expected_block(
    tmp_path: Path,
) -> None:
    root = _test_file(
        tmp_path,
        "import pytest\n\n\ndef test_a():\n    assert m.ratio(1, 4) == pytest.approx(0.25)\n",
    )
    e_lines = [
        "assert 0.75 == 0.25 ± 2.5e-07",
        "comparison failed",
        "Obtained: 0.75",
        "Expected: 0.25 ± 2.5e-07",
        "+  where 0.75 = <function ratio at 0x7f00>(1, 4)",
        "+    where <function ratio at 0x7f00> = m.ratio",
    ]

    found = comparison(root, "tests/test_x.py", 5, e_lines)

    assert found is not None
    # pytest names the function by its address, so the test's own text names the call.
    assert found.text() == "expected 0.25 ± 2.5e-07, got 0.75 from m.ratio(1, 4)"
    assert found.restates == tuple(e_lines)


def test_comparison_reads_is_none_and_a_method_call(tmp_path: Path) -> None:
    root = _test_file(
        tmp_path,
        "def test_a():\n    cart = Cart()\n    assert cart.label('a') is None\n",
    )
    e_lines = [
        "AssertionError: assert 'A' is None",
        "+  where 'A' = label('a')",
        "+    where label = <shop.Cart object at 0x7f00>.label",
    ]

    found = comparison(root, "tests/test_x.py", 3, e_lines)

    assert found is not None
    # pytest's `label('a')` drops the object the method was called on.
    assert found.text() == "expected None, got 'A' from cart.label('a')"
    assert found.restates == tuple(e_lines)


def test_comparison_reads_a_name_the_test_gives_the_expected_value(tmp_path: Path) -> None:
    root = _test_file(
        tmp_path,
        "def test_a():\n    expected = [1, 2, 3]\n    assert items() == expected\n",
    )
    e_lines = ["assert [1, 2] == [1, 2, 3]", "Right contains one more item: 3"]

    found = comparison(root, "tests/test_x.py", 3, e_lines)

    assert found is not None
    assert found.text() == "expected [1, 2, 3], got [1, 2] from items()"
    assert found.restates == ("assert [1, 2] == [1, 2, 3]",)


def test_comparison_reads_an_assertion_over_several_lines(tmp_path: Path) -> None:
    root = _test_file(tmp_path, "def test_a():\n    assert total(\n        [5.0],\n    ) == 5.0\n")

    found = comparison(root, "tests/test_x.py", 2, ["assert 6.0 == 5.0"])

    assert found is not None
    assert found.text() == "expected 5.0, got 6.0 from total([5.0])"


@pytest.mark.parametrize(
    ("statement", "e_lines"),
    [
        # Neither side reads as the expected value, or both do.
        ("assert a == b", ["assert 2.0 == 1.0"]),
        ("assert 1 == 2", ["assert 1 == 2"]),
        # Not one `==` or `is`.
        ("assert f() != 3", ["assert 3 != 3"]),
        ("assert 1 < f() == 3", ["assert 1 < 3 == 3"]),
        # pytest printed no values (`--assert=plain`).
        ("assert f() == 3", ["AssertionError"]),
        # The line is not an assertion.
        ("check(f(), 3)", ["AssertionError: 2 != 3"]),
    ],
)
def test_comparison_says_nothing_it_cannot_read(
    tmp_path: Path, statement: str, e_lines: list[str]
) -> None:
    root = _test_file(tmp_path, f"def test_a():\n    {statement}\n")

    assert comparison(root, "tests/test_x.py", 2, e_lines) is None


# --- called_functions ------------------------------------------------------------------------

PACKAGE = {
    "pyproject.toml": '[project]\nname = "shop"\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    "src/shop/__init__.py": "from .basket import Basket\nfrom .pricing import total\n",
    "src/shop/pricing.py": (
        "def total(prices):\n    return sum(prices)\n\n\ndef ratio(a, b):\n    return a / b\n"
    ),
    "src/shop/basket.py": (
        "class Basket:\n"
        "    def __init__(self, items):\n"
        "        self.items = items\n"
        "\n"
        "    def count(self):\n"
        "        return len(self.items)\n"
        "\n"
        "    @staticmethod\n"
        "    def empty():\n"
        "        return Basket([])\n"
    ),
    "tests/__init__.py": "",
    "tests/helpers.py": "def build():\n    return [2.0]\n",
}

STYLES = """import json

import pytest

import shop.pricing
import shop.pricing as pricing
from shop import Basket, total
from shop import pricing as pricing_mod

from .helpers import build


def make():
    return [1.0]


def test_calls(basket):
    assert total(build()) == make()
    assert pricing.ratio(1, 2) == shop.pricing.ratio(2, 4) == pricing_mod.ratio(3, 6)
    assert Basket.empty().count() == Basket([1]).count()
    cart = Basket([1])
    assert cart.count() == 2
    assert basket.count() == 2
    again = Basket([1])
    again = Basket([2])
    assert again.count() == 2
    assert json.dumps(len([1])) == pytest.approx(1)
    with pytest.raises(ValueError):
        total([1.0])
"""


def _called(root: Path, line: int) -> list[str]:
    return [item.text() for item in called_functions(root, "tests/test_x.py", line)]


def test_called_functions_follow_the_test_files_imports_to_the_project(tmp_path: Path) -> None:
    root = _write(tmp_path, {**PACKAGE, "tests/test_x.py": STYLES})

    # A name re-exported by the package, a relative import, and the test file's own helper.
    assert _called(root, 18) == [
        "total() at src/shop/pricing.py:1",
        "build() at tests/helpers.py:1",
        "make() at tests/test_x.py:13",
    ]
    # A module alias, a dotted module path, and a submodule imported from its package.
    assert _called(root, 19) == [
        "pricing.ratio() at src/shop/pricing.py:5",
        "shop.pricing.ratio() at src/shop/pricing.py:5",
        "pricing_mod.ratio() at src/shop/pricing.py:5",
    ]
    # A static method, and a class (its constructor).
    assert _called(root, 20) == [
        "Basket.empty() at src/shop/basket.py:9",
        "Basket() at src/shop/basket.py:1",
    ]


def test_called_functions_follow_a_local_made_from_a_project_class(tmp_path: Path) -> None:
    root = _write(tmp_path, {**PACKAGE, "tests/test_x.py": STYLES})

    assert _called(root, 22) == ["cart.count() at src/shop/basket.py:5"]
    # A fixture argument, or a name bound twice, could hold anything.
    assert _called(root, 23) == []
    assert _called(root, 26) == []


def test_called_functions_leave_out_installed_code_and_the_block_below_a_line(
    tmp_path: Path,
) -> None:
    root = _write(tmp_path, {**PACKAGE, "tests/test_x.py": STYLES})

    # json, len and pytest are not the project's code.
    assert _called(root, 27) == []
    # The `with` line calls pytest.raises; the total() call below it is another line.
    assert _called(root, 28) == []


def test_a_class_is_not_read_as_a_module_with_its_name_in_another_case(tmp_path: Path) -> None:
    # `from shop import Basket` with shop/basket.py: on a file system that ignores case,
    # shop/Basket.py "exists", but Python's import would not find it.
    root = _write(
        tmp_path,
        {
            **PACKAGE,
            "tests/test_x.py": "from shop import Basket\n\n\ndef test_a():\n    Basket.empty()\n",
        },
    )

    assert called_functions(root, "tests/test_x.py", 5) == (
        CalledFunction("Basket.empty", "src/shop/basket.py", 9),
    )


def test_called_functions_find_a_flat_layout_and_a_configured_pythonpath(tmp_path: Path) -> None:
    root = _write(
        tmp_path,
        {
            "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = "lib"\n',
            "flat.py": "def one():\n    return 1\n",
            "lib/deep/mod.py": "def two():\n    return 2\n",
            ".venv/lib/site-packages/vendored.py": "def three():\n    return 3\n",
            "tests/test_x.py": (
                "from deep.mod import two\nfrom flat import one\nfrom vendored import three\n\n\n"
                "def test_a():\n    assert one() + two() + three() == 0\n"
            ),
        },
    )

    assert _called(root, 7) == ["one() at flat.py:1", "two() at lib/deep/mod.py:1"]


def test_called_functions_stop_on_locals_made_from_each_other(tmp_path: Path) -> None:
    root = _test_file(
        tmp_path, "def test_a():\n    a = b.f()\n    b = a.g()\n    assert a.h() == 1\n"
    )

    assert _called(root, 4) == []


# --- end to end, through pytest ----------------------------------------------------------------

E2E_TESTS = """import pytest

from shop import Basket, total
from shop import pricing


def test_total():
    assert total([2.0, 3.0]) == 6.0


def test_approx():
    assert pricing.ratio(1, 4) == pytest.approx(0.5)


def test_method():
    basket = Basket([1, 2])
    assert basket.count() is None


def test_raises():
    assert pricing.ratio(1, 0) == 0
"""


def test_doctor_reports_expected_got_and_the_called_code_from_a_real_pytest_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {key: value for key, value in PACKAGE.items() if not key.startswith("tests/")}
    root = _write(tmp_path / "shop", {**files, "tests/test_cart.py": E2E_TESTS})
    monkeypatch.delenv(NO_TOOLS_ENV, raising=False)
    monkeypatch.chdir(root)

    rc = doctor.main(["--no-workspace", "--format", "json"])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    found = {item["symbol"]: item for item in payload["findings"]}
    assert sorted(found) == ["test_approx", "test_method", "test_raises", "test_total"]

    total_test = found["test_total"]
    assert total_test["evidence"]["comparison"] == {
        "expected": "6.0",
        "got": "5.0",
        "from": "total([2.0, 3.0])",
    }
    assert total_test["evidence"]["called"] == [
        {"name": "total", "file": "src/shop/pricing.py", "line": 1}
    ]
    assert total_test["fix"]["text"] == (
        "make total([2.0, 3.0]) return 6.0, or correct the expected value"
    )

    approx = found["test_approx"]["evidence"]["comparison"]
    assert (approx["expected"].split(" ")[0], approx["got"]) == ("0.5", "0.25")
    assert approx["from"] == "pricing.ratio(1, 4)"

    method = found["test_method"]["evidence"]
    assert method["comparison"] == {"expected": "None", "got": "2", "from": "basket.count()"}
    assert method["called"] == [{"name": "basket.count", "file": "src/shop/basket.py", "line": 5}]

    # An exception, not a comparison: no expected and got, but the call is still named.
    raises = found["test_raises"]
    assert raises["evidence"]["comparison"] is None
    assert raises["evidence"]["called"] == [
        {"name": "pricing.ratio", "file": "src/shop/pricing.py", "line": 5}
    ]
    assert raises["code"] == "ZeroDivisionError"
