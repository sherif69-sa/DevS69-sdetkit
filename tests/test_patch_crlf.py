"""`sdetkit patch` on files with CRLF line ends, as Git for Windows checks them out.

The fixtures are written as bytes, so these tests behave the same on every platform.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import sdetkit.patch as patch

_INSERT_X = {"op": "insert_after", "pattern": r"^MARK$", "text": "X\n"}


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ops: list[dict], *flags: str) -> int:
    spec = {"spec_version": 1, "files": [{"path": "a.txt", "ops": ops}]}
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return patch.main(["spec.json", "--root", ".", *flags])


def test_apply_ops_matches_line_ends_in_a_crlf_file_and_keeps_crlf(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"A\r\nB\r\nC\r\n")

    old, new = patch.apply_ops(
        f,
        [
            {"op": "insert_before", "pattern": r"^B$", "text": "X\n"},
            {"op": "replace_once", "pattern": r"^C$", "repl": "D"},
            {"op": "insert_after", "pattern": r"^A$", "text": "Y\n"},
        ],
    )

    assert old == "A\r\nB\r\nC\r\n"
    assert new == "A\r\nY\r\nX\r\nB\r\nD\r\n"


def test_crlf_file_is_written_back_with_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.txt").write_bytes(b"MARK\r\nY\r\n")

    assert _run(tmp_path, monkeypatch, [_INSERT_X]) == 0

    assert (tmp_path / "a.txt").read_bytes() == b"MARK\r\nX\r\nY\r\n"
    assert "+X\n" in capsys.readouterr().out


def test_crlf_diff_reads_the_same_as_the_lf_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.txt").write_bytes(b"MARK\nY\n")
    assert _run(tmp_path, monkeypatch, [_INSERT_X], "--dry-run") == 0
    lf_out = capsys.readouterr().out

    (tmp_path / "a.txt").write_bytes(b"MARK\r\nY\r\n")
    assert _run(tmp_path, monkeypatch, [_INSERT_X], "--dry-run") == 0
    crlf_out = capsys.readouterr().out

    assert "\r" not in crlf_out
    assert crlf_out == lf_out
    assert (tmp_path / "a.txt").read_bytes() == b"MARK\r\nY\r\n"


def test_check_on_a_crlf_file_reports_the_change_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_bytes(b"MARK\r\n")

    assert _run(tmp_path, monkeypatch, [_INSERT_X], "--check") == 1
    assert (tmp_path / "a.txt").read_bytes() == b"MARK\r\n"


def test_crlf_insert_is_idempotent_even_when_the_spec_text_uses_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.txt").write_bytes(b"MARK\r\n")
    ops = [{"op": "insert_after", "pattern": r"^MARK$", "text": "X\\r\\n"}]

    assert _run(tmp_path, monkeypatch, ops) == 0
    assert (tmp_path / "a.txt").read_bytes() == b"MARK\r\nX\r\n"

    capsys.readouterr()
    assert _run(tmp_path, monkeypatch, ops, "--check") == 0
    assert capsys.readouterr().out.strip() == "no changes"


_PY_SOURCE = (
    '"""Doc."""\n'
    "import os\n"
    "\n"
    "\n"
    "class A:\n"
    "    def f(self):\n"
    "        return 1\n"
    "\n"
    "\n"
    "def g():\n"
    "    # BEGIN\n"
    "    x = 1\n"
    "    # END\n"
    "    return os.sep\n"
)


@pytest.mark.parametrize(
    "op",
    [
        {"op": "insert_after", "pattern": r"^([ \t]*)x = 1$", "text": "<<INDENT>>y = 2\n"},
        {"op": "insert_before", "pattern": r"^def g\(\):$", "text": "# g\n"},
        {"op": "replace_once", "pattern": r"^(\s*)return 1$", "repl": r"\1return 2"},
        {
            "op": "replace_block",
            "start": r"^([ \t]*)# BEGIN$",
            "end": r"^[ \t]*# END$",
            "text": "<<INDENT>># BEGIN\n<<INDENT>>x = 3\n",
        },
        {
            "op": "replace_or_insert_block",
            "start": r"^# NOPE$",
            "end": r"^# NOPE END$",
            "insert_after": r"^import os$",
            "text": "import re\n",
        },
        {"op": "ensure_import", "name": "json"},
        {"op": "upsert_def", "name": "h", "text": "def h():\n    return 3\n"},
        {"op": "upsert_class", "name": "B", "text": "class B:\n    pass\n"},
        {
            "op": "upsert_method",
            "class": "A",
            "name": "k",
            "text": "<<INDENT>>def k(self):\n<<INDENT>>    return 4\n",
        },
    ],
    ids=lambda op: op["op"],
)
def test_crlf_file_gets_the_same_edit_as_its_lf_twin(tmp_path: Path, op: dict) -> None:
    lf_file = tmp_path / "lf.py"
    crlf_file = tmp_path / "crlf.py"
    lf_file.write_bytes(_PY_SOURCE.encode("utf-8"))
    crlf_file.write_bytes(_PY_SOURCE.replace("\n", "\r\n").encode("utf-8"))

    _, lf_new = patch.apply_ops(lf_file, [op])
    _, crlf_new = patch.apply_ops(crlf_file, [op])

    assert lf_new != _PY_SOURCE
    assert crlf_new == lf_new.replace("\n", "\r\n")


def test_skip_if_contains_matches_line_ends_in_a_crlf_file(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"MARK\r\nX\r\n")

    old, new = patch.apply_ops(f, [{**_INSERT_X, "text": "Y\n", "skip_if_contains": r"^X$"}])

    assert new == old


def test_mixed_line_ends_are_left_as_they_are(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"A\r\nB\nC\r\n")

    _, new = patch.apply_ops(f, [{"op": "replace_once", "pattern": r"^B$", "repl": "D"}])

    assert new == "A\r\nD\nC\r\n"
    with pytest.raises(patch.PatchSpecError, match="expected 1 match, got 0"):
        patch.apply_ops(f, [{"op": "replace_once", "pattern": r"^A$", "repl": "D"}])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A\r\nB\r\n", True),
        ("A\r\nB", True),
        ("A\nB\n", False),
        ("A\r\nB\n", False),
        ("A\r\nB\rC\r\n", False),
        ("no line break", False),
        ("", False),
    ],
)
def test_uses_crlf_throughout(text: str, expected: bool) -> None:
    assert patch._uses_crlf_throughout(text) is expected
