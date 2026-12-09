"""`sdetkit experimental <command>` (PRODUCT_PLAN.md 1.7).

A command that has not earned the main help (3.6) lives here: the main help leaves it out,
`sdetkit experimental --help` lists it, and every run of it, under either name, prints a stamp
on stderr so its output is never read as a proven result. Which commands are experimental is
1.8's list; these tests plant one.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from sdetkit import cli


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    recorded: list[tuple[str, list[str]]] = []

    def _fake_run(module_name: str, args: list[str]) -> int:
        recorded.append((module_name, list(args)))
        return 0

    monkeypatch.setattr(cli, "_run_module_main", _fake_run)
    monkeypatch.setattr(cli, "EXPERIMENTAL", frozenset({"chaos"}))
    return recorded


def test_an_experimental_command_runs_under_the_namespace_with_its_stamp(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["experimental", "chaos", "--seed", "1"])

    assert rc == 0
    command = cli.COMMANDS["chaos"]
    assert calls == [(command.module, [*command.prefix, "--seed", "1"])]
    captured = capsys.readouterr()
    assert captured.err.startswith("experimental: `sdetkit chaos`")
    assert captured.out == ""


def test_its_old_name_still_runs_and_is_stamped_too(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["chaos"]) == 0

    assert len(calls) == 1
    assert "experimental: `sdetkit chaos`" in capsys.readouterr().err


def test_the_stamp_reaches_the_command_s_own_output(
    calls: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []
    monkeypatch.setattr(
        cli,
        "_run_module_main",
        lambda module, args: seen.append(cli.os.environ.get("SDETKIT_EXPERIMENTAL")) or 0,
    )

    cli.main(["experimental", "chaos"])

    assert seen == ["chaos"]
    assert "SDETKIT_EXPERIMENTAL" not in cli.os.environ


def test_a_command_that_is_not_experimental_is_refused_under_the_namespace(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["experimental", "doctor"]) == 2

    assert calls == []
    assert "`sdetkit doctor` is not experimental: run `sdetkit doctor`" in capsys.readouterr().err


def test_an_unknown_name_is_refused(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["experimental", "teleport"]) == 2

    assert calls == []
    assert "unknown experimental command: teleport" in capsys.readouterr().err


def test_the_namespace_help_lists_the_experimental_commands(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["experimental", "--help"]) == 0

    out = capsys.readouterr().out
    assert "usage: sdetkit experimental <command> [options]" in out
    assert "chaos" in out
    assert cli.COMMANDS["chaos"].help in out


def test_with_no_command_it_says_what_it_expects(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["experimental"]) == 2

    assert "experimental error: expected a command (chaos)" in capsys.readouterr().err


def test_with_nothing_experimental_the_help_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "EXPERIMENTAL", frozenset())

    assert cli.main(["experimental", "--help"]) == 0

    assert "No command is experimental." in capsys.readouterr().out


def test_the_main_help_lists_the_namespace_but_not_its_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "EXPERIMENTAL", frozenset({"chaos"}))

    text = cli._build_root_parser().format_help()

    listed = {line.split()[0] for line in text.splitlines() if line.startswith("    ")}
    assert "experimental" in listed
    assert "chaos" not in listed
    assert "doctor" in listed


def test_every_experimental_name_is_a_real_command_or_subcommand() -> None:
    for name in cli.EXPERIMENTAL:
        group, _, sub = name.partition(" ")
        assert group in set(cli.COMMANDS) - {"experimental"}, name
        assert not sub or sub in cli.SUBCOMMANDS[group], name


def test_the_installed_entry_point_runs_the_namespace() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "experimental", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert proc.returncode == 0, proc.stderr
    assert "usage: sdetkit experimental" in proc.stdout
