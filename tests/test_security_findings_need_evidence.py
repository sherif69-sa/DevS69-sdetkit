"""A security error names code whose input comes from outside, not a variable's name (plan 1.2, #2).

On click, `security scan` reported four errors and failed `gate release`:
- `open(filename, ...)` in click's `LazyFile` and in an example, flagged because the variable is
  called `filename`: a library opening the file its caller names is its job;
- `pickle.loads(pickle.dumps(value))` in two tests: a round trip of the test's own object.

An uncontrolled path read is a web request choosing the file. A command line, `input()` and
the environment belong to the person running the program.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit.gates.security_gate import scan_repo


def _rules(tmp_path: Path, source: str) -> list[str]:
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "mod.py").write_text(source, encoding="utf-8")
    return [finding.rule_id for finding in scan_repo(tmp_path)]


@pytest.mark.parametrize(
    "source",
    [
        # click's LazyFile
        "class LazyFile:\n"
        "    def __init__(self, filename, mode='r'):\n"
        "        if 'r' in mode:\n"
        "            open(filename, mode).close()\n",
        # click's examples/aliases
        "def write_config(self, filename):\n"
        "    with open(filename, 'wb') as file:\n"
        "        file.write(b'')\n",
        "def read_user(user_path):\n    return Path(user_path).read_text()\n",
        "def load(filepath):\n    return open(str(filepath)).read()\n",
        "import sys\nopen(sys.argv[1]).read()\n",
        "path = input('file? ')\nopen(path).read()\n",
        "import os\n\n"
        "def f():\n    summary = os.environ.get('GITHUB_STEP_SUMMARY')\n    return open(summary, 'a')\n",
    ],
    ids=["lazyfile", "example", "parameter-path", "parameter-str", "argv", "input", "environ"],
)
def test_a_path_the_caller_or_user_gives_is_not_an_uncontrolled_read(
    tmp_path: Path, source: str
) -> None:
    assert "SEC_UNCONTROLLED_PATH_EXPRESSION" not in _rules(tmp_path, source)


@pytest.mark.parametrize(
    "source",
    [
        "from flask import request\n\n"
        "def view():\n    name = request.args.get('name')\n    return open(name).read()\n",
        "from flask import request\n\ndef view():\n    return open(request.args['name']).read()\n",
        "from flask import request\n\n"
        "def view():\n    name = request.form['f']\n    return Path(str(name)).read_text()\n",
    ],
    ids=["request-var", "request-direct", "request-form"],
)
def test_a_path_a_web_request_supplies_is_an_uncontrolled_read(tmp_path: Path, source: str) -> None:
    assert "SEC_UNCONTROLLED_PATH_EXPRESSION" in _rules(tmp_path, source)


def test_a_request_value_in_another_function_does_not_taint_this_one(tmp_path: Path) -> None:
    source = (
        "from flask import request\n\n"
        "def a():\n    path = request.args['p']\n    return path\n\n"
        "def b(path):\n    return open(path).read()\n"
    )

    assert "SEC_UNCONTROLLED_PATH_EXPRESSION" not in _rules(tmp_path, source)


def test_a_pickle_round_trip_of_the_programs_own_object_is_not_insecure(tmp_path: Path) -> None:
    source = "import pickle\n\ncopy = lambda value: pickle.loads(pickle.dumps(value))\n"

    assert "SEC_INSECURE_DESERIALIZATION" not in _rules(tmp_path, source)


@pytest.mark.parametrize(
    "source",
    [
        "import pickle\n\ndef f(data):\n    return pickle.loads(data)\n",
        "import pickle\n\ndef f(fh):\n    return pickle.load(fh)\n",
    ],
)
def test_unpickling_data_from_elsewhere_is_still_insecure(tmp_path: Path, source: str) -> None:
    assert "SEC_INSECURE_DESERIALIZATION" in _rules(tmp_path, source)
