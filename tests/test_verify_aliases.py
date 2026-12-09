"""`sdetkit verify` stops re-exposing other commands (PRODUCT_PLAN.md 1.10).

21 of verify's subcommands ran a command that already has its own name (`verify chaos` is
`sdetkit chaos`). Each still runs for one release, with a deprecation line on stderr naming the
command to use, and `sdetkit verify --help` lists only what is verify's own.
"""

from __future__ import annotations

import contextlib
import io
import re

import pytest

from sdetkit import cli

ALIASES = {
    "flake": "flake-hunter",
    "impact": "test-impact",
    "quarantine": "quarantine",
    "blast-radius": "blast-radius",
    "heal": "heal",
    "chaos": "chaos",
    "shard": "shard",
    "trend": "trend",
    "genome": "genome",
    "polyglot": "polyglot",
    "perf": "perf",
    "provenance": "provenance",
    "bisect": "bisect",
    "slo": "slo",
    "cluster": "cluster",
    "shadow": "shadow",
    "ship": "ship",
    "advise": "advise",
    "replay": "replay",
    "prune": "prune",
    "mocks": "mocks",
}
OWN = {"change", "patch", "score", "benchmark", "merge", "isolated", "network", "inventory",
       "mutation"}  # fmt: skip


def _run(args: list[str]) -> tuple[object, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc: object = cli.main(args)
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


def test_the_aliases_are_the_verify_copies_of_other_commands() -> None:
    verify = {old: new for old, new in cli.DEPRECATED_ALIASES.items() if old.startswith("verify ")}
    # `heal` itself became `auto-fix --verify` (plan item 1.10), so `verify heal` names that.
    assert verify == {
        f"verify {sub}": "auto-fix --verify" if sub == "heal" else top
        for sub, top in ALIASES.items()
    }
    assert set(cli.SUBCOMMANDS["verify"]) == OWN | set(ALIASES)


def test_every_copy_that_runs_another_command_s_module_is_an_alias() -> None:
    # `verify benchmark` runs the benchmark harness differently from `perf`: it is verify's own.
    modules = {command.module for name, command in cli.COMMANDS.items() if name != "verify"}
    copies = {sub for sub, (module, _) in cli.SUBCOMMANDS["verify"].items() if module in modules}
    assert copies == set(ALIASES) | {"benchmark"}


@pytest.mark.parametrize(("sub", "top"), sorted(ALIASES.items()))
def test_an_alias_does_what_its_command_does_and_says_which_command_that_is(
    sub: str, top: str
) -> None:
    rc, out, err = _run(["verify", sub, "--help"])
    top_rc, top_out, _top_err = _run([top, "--help"])

    def usage_free(text: str) -> str:
        return re.sub(r"usage: \S+( \S+)*? (?=\[|-|$)", "usage: X ", text)

    assert (rc, usage_free(out)) == (top_rc, usage_free(top_out))
    new = cli.DEPRECATED_ALIASES[f"verify {sub}"]
    experimental = new.split()[0] in cli.EXPERIMENTAL
    shown = f"sdetkit experimental {new}" if experimental else f"sdetkit {new}"
    assert err.splitlines()[0] == (
        f"deprecated: `sdetkit verify {sub}` is `{shown}`; the old name goes in the next release."
    )


def test_verify_help_lists_only_its_own_subcommands() -> None:
    _rc, out, _err = _run(["verify", "--help"])

    listed = {line.split()[0] for line in out.splitlines()[3:] if line.startswith("  ")}
    # Since plan item 1.11 verify's own subcommands other than `change` are experimental.
    assert listed == {sub for sub in OWN if f"verify {sub}" not in cli.EXPERIMENTAL} == {"change"}


def test_verify_s_own_subcommands_print_no_deprecation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_run_module_main", lambda module, args: 0)

    rc, _out, err = _run(["verify", "change", "--x"])

    assert rc == 0
    assert err == ""
