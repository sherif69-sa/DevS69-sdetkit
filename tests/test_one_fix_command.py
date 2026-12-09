"""`heal` and `auto-fix` become one command, `auto-fix` (PRODUCT_PLAN.md 1.10, Shiko 2026-12-09).

They ran one module under two names. `auto-fix` gains heal's two extra steps, re-running the
impacted tests (`--verify`) and hunting one flaky test into quarantine (`--flaky-test`). `heal`
keeps working for one release, as before, with a deprecation line naming `auto-fix --verify`.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import auto_fix, cli

# `auto-fix` is experimental since plan item 1.11, so the line names its experimental form.
HEAL_LINE = (
    "deprecated: `sdetkit {old}` is `sdetkit experimental auto-fix --verify`; the old name goes "
    "in the next release."
)
STAMP = "experimental: `sdetkit auto-fix`"


def _run(args: list[str]) -> tuple[object, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc: object = cli.main(args)
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


@pytest.fixture
def heal_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_heal(root: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append({"root": root, **kwargs})
        return {"schema_version": auto_fix.HEAL_SCHEMA_VERSION, "verdict": "SHIP"}

    monkeypatch.setattr(auto_fix, "heal_workspace", fake_heal)
    return calls


def test_auto_fix_verify_runs_heal_s_steps(
    tmp_path: Path, heal_calls: list[dict[str, Any]]
) -> None:
    rc, out, err = _run(["auto-fix", "--repo-root", str(tmp_path), "--verify", "--format", "json"])

    assert rc == 0, err
    assert json.loads(out)["schema_version"] == auto_fix.HEAL_SCHEMA_VERSION
    assert heal_calls[0]["verify"] is True
    assert heal_calls[0]["target_test"] is None
    assert heal_calls[0]["apply"] is False
    assert err.startswith(STAMP) and len(err.splitlines()) == 1


def test_auto_fix_flaky_test_hunts_that_test(
    tmp_path: Path, heal_calls: list[dict[str, Any]]
) -> None:
    rc, _out, err = _run(
        ["auto-fix", "--repo-root", str(tmp_path), "--flaky-test", "tests/t.py::test_x"]
    )

    assert rc == 0, err
    assert heal_calls[0]["target_test"] == "tests/t.py::test_x"
    assert heal_calls[0]["verify"] is False


def test_plain_auto_fix_is_unchanged(tmp_path: Path, heal_calls: list[dict[str, Any]]) -> None:
    (tmp_path / "mod.py").write_text("x = 1\n", encoding="utf-8")

    _rc, out, _err = _run(["auto-fix", "--repo-root", str(tmp_path), "--format", "json"])

    assert heal_calls == []
    assert json.loads(out).get("schema_version") != auto_fix.HEAL_SCHEMA_VERSION


@pytest.mark.parametrize("args", [["heal"], ["verify", "heal"]])
def test_heal_still_runs_and_names_auto_fix_verify(
    tmp_path: Path, heal_calls: list[dict[str, Any]], args: list[str]
) -> None:
    rc, out, err = _run([*args, "--repo-root", str(tmp_path), "--format", "json"])

    assert rc == 0
    assert json.loads(out)["schema_version"] == auto_fix.HEAL_SCHEMA_VERSION
    assert heal_calls[0]["verify"] is True
    assert err.splitlines()[0] == HEAL_LINE.format(old=" ".join(args))


def test_an_argument_spelled_heal_does_not_switch_auto_fix_to_heal(
    tmp_path: Path, heal_calls: list[dict[str, Any]]
) -> None:
    _rc, out, _err = _run(
        ["auto-fix", "--repo-root", str(tmp_path), "--text", "heal", "--format", "json"]
    )

    assert heal_calls == []
    assert json.loads(out).get("schema_version") != auto_fix.HEAL_SCHEMA_VERSION


def test_the_main_help_lists_neither_auto_fix_nor_heal() -> None:
    # `auto-fix` moved under `sdetkit experimental` in plan item 1.11; `heal` is its old name.
    text = cli._build_root_parser().format_help()

    names = {
        line.split()[0] for line in text.splitlines() if line.startswith("    ") and line[4] != " "
    }
    assert "auto-fix" not in names and "auto-fix" in cli.EXPERIMENTAL
    assert "heal" not in names


def test_auto_fix_help_lists_heal_s_options() -> None:
    _rc, out, _err = _run(["auto-fix", "--help"])

    assert "--verify" in out
    assert "--flaky-test" in out
