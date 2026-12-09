"""The commands moved under `sdetkit experimental` (PRODUCT_PLAN.md 1.8, the shallow list 2.4).

Shiko approved the list on 2026-12-09. Each one still runs under its old name, so no workflow or
script breaks, but the main help leaves it out and every run prints the experimental stamp. A
copy of one under a command that stays (`verify ship`, `diagnose advise`) is experimental too,
so no name runs it unstamped. `intelligence upgrade-audit` is the one subcommand of a moved
command that stays proven: `doctor --upgrade-audit` points to it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sdetkit import cli

APPROVED = {
    # Re-read other commands' output, or check that files exist.
    "kv", "trend", "slo", "shadow", "serve", "inspect-compare", "inspect-project", "readiness",
    "adaptive", "ci", "review", "index", "kits",
    # Kits and helpers.
    "intelligence", "integration", "forensics", "contract", "example", "notify",
    # Evidence and report chains.
    "release", "evidence", "report", "mission-control",
    # Adoption.
    "adoption-proof-recommendations", "adoption-repo-topology", "fit", "adoption", "dev",
    # Phase 0 verdict commands, until they earn their place back.
    "cockpit", "radar", "scan", "ship", "boost", "advise", "release-room",
}  # fmt: skip
COPIES = {"verify trend", "verify slo", "verify shadow", "verify ship", "verify advise",
          "diagnose advise"}  # fmt: skip
# Plan item 1.11: everything outside plan 3.6's main help list, and verify's own subcommands
# other than `change` (tests/test_main_help_list.py checks the list itself).
MOVED_IN_1_11 = {
    "chaos", "diagnose", "auto-fix", "adoption-surface", "repo", "init", "maintenance", "apiget",
    "cassette-get", "quarantine", "test-impact", "blast-radius", "shard", "genome", "polyglot",
    "perf", "provenance", "context", "bisect", "cluster", "replay", "prune", "verify-mocks",
    "mocks", "patch", "inspect", "policy", "ops", "workflow-governance-report",
}  # fmt: skip
VERIFY_OWN = {f"verify {sub}" for sub in
              ("patch", "score", "benchmark", "merge", "isolated", "network", "inventory",
               "mutation")}  # fmt: skip
TOP_LEVEL = APPROVED | MOVED_IN_1_11
SRC = Path(cli.__file__).resolve().parents[1]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    recorded: list[tuple[str, list[str]]] = []

    def _fake_run(module_name: str, args: list[str]) -> int:
        recorded.append((module_name, list(args)))
        return 0

    monkeypatch.setattr(cli, "_run_module_main", _fake_run)
    return recorded


def test_the_list_is_the_approved_one() -> None:
    assert set(cli.EXPERIMENTAL) == APPROVED | COPIES | MOVED_IN_1_11 | VERIFY_OWN
    assert set(cli.EXPERIMENTAL_PROVEN) == {"intelligence upgrade-audit"}


def test_every_copy_of_a_moved_command_is_on_the_list() -> None:
    # Under a command that stays, a copy of a moved command is experimental or an old name.
    copies = {
        f"{group} {sub}"
        for group, table in cli.SUBCOMMANDS.items()
        if group not in TOP_LEVEL
        for sub in table
        if sub in TOP_LEVEL
    }
    assert copies <= set(cli.EXPERIMENTAL) | set(cli.DEPRECATED_ALIASES)
    assert COPIES <= set(cli.EXPERIMENTAL)


def test_the_main_help_lists_only_what_stays() -> None:
    text = cli._build_root_parser().format_help()

    # A command's line starts with four spaces; a wrapped help line starts with more.
    listed = {m[1] for line in text.splitlines() if (m := re.match(r"^    (\S+)", line))}
    assert listed == set(cli.COMMANDS) - TOP_LEVEL - set(cli.DEPRECATED_ALIASES)


@pytest.mark.parametrize("group", ["verify", "diagnose"])
def test_a_group_s_help_leaves_out_its_experimental_copies(
    group: str, calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main([group, "--help"])

    listed = {
        line.split()[0] for line in capsys.readouterr().out.splitlines()[3:] if line[:2] == "  "
    }
    hidden = {name.split()[1] for name in cli.EXPERIMENTAL if name.startswith(group + " ")}
    assert listed & hidden == set()
    old_names = {name.split()[1] for name in cli.DEPRECATED_ALIASES if name.startswith(group + " ")}
    assert listed == set(cli.SUBCOMMANDS[group]) - hidden - old_names


@pytest.mark.parametrize("name", sorted(APPROVED))
def test_a_moved_command_still_runs_under_its_old_name_with_the_stamp(
    name: str, calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    # A command with subcommands needs one to run: its first.
    sub = [next(iter(cli.SUBCOMMANDS[name]))] if name in cli.SUBCOMMANDS else []
    assert cli.main([name, *sub, "--flag"]) == 0

    assert len(calls) == 1
    assert capsys.readouterr().err.startswith(f"experimental: `sdetkit {name}`")


@pytest.mark.parametrize("name", sorted(COPIES))
def test_a_copy_runs_under_both_names_with_the_stamp(
    name: str, calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    group, sub = name.split()

    assert cli.main([group, sub, "--flag"]) == 0
    assert cli.main(["experimental", group, sub, "--flag"]) == 0

    module = cli.SUBCOMMANDS[group][sub][0]
    assert calls == [(module, ["--flag"]), (module, ["--flag"])]
    err = capsys.readouterr().err
    assert err.count(f"experimental: `sdetkit {name}`") == 2


def test_the_namespace_help_lists_every_moved_command_and_copy(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["experimental", "--help"])

    out = capsys.readouterr().out
    for name in APPROVED | COPIES:
        assert re.search(rf"^  {re.escape(name)}\s", out, re.MULTILINE), name


def test_upgrade_audit_stays_proven(
    calls: list[tuple[str, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["intelligence", "upgrade-audit", "--format", "md"]) == 0
    assert capsys.readouterr().err == ""

    assert cli.main(["intelligence", "flake", "classify"]) == 0
    assert "experimental: `sdetkit intelligence`" in capsys.readouterr().err


def test_doctor_s_pointer_to_the_upgrade_audit_is_a_proven_command() -> None:
    text = (SRC / "doctor_upgrade_audit.py").read_text(encoding="utf-8")

    assert "python -m sdetkit intelligence upgrade-audit" in text


# Commands that stay in the main help, and the files whose suggestions they print.
_STAYING_SOURCES = (
    "gates/gate.py",
    "doctor_prescriptions.py",
    "doctor_diagnosis.py",
    "doctor_upgrade_audit.py",
    "adaptive_diagnosis.py",
    "investigate.py",
    "change_verifier.py",
    "flake_hunter/hunt.py",
    "gates/security_gate.py",
)


@pytest.mark.parametrize("relative", _STAYING_SOURCES)
def test_a_staying_command_suggests_a_moved_one_by_its_experimental_name(relative: str) -> None:
    text = (SRC / relative).read_text(encoding="utf-8")
    names = "|".join(re.escape(name) for name in sorted(TOP_LEVEL, key=len, reverse=True))

    found = re.findall(rf"python -m sdetkit ({names})(?![\w-])( [\w-]+)?", text)
    old = [f"{name}{sub}" for name, sub in found if f"{name}{sub}" not in cli.EXPERIMENTAL_PROVEN]
    assert old == []


def test_the_public_surface_marks_exactly_the_moved_commands_experimental() -> None:
    import json

    from sdetkit.public_surface_contract import PUBLIC_SURFACE_CONTRACT

    experimental = {
        command
        for family in PUBLIC_SURFACE_CONTRACT
        if family.stability_tier == "Experimental / incubator"
        for command in family.top_level_commands
        if " " not in command
    }
    others = {
        command
        for family in PUBLIC_SURFACE_CONTRACT
        if family.stability_tier != "Experimental / incubator"
        for command in family.top_level_commands
    }
    assert experimental == TOP_LEVEL
    assert others & TOP_LEVEL == set()

    surface = json.loads((SRC / "public_command_surface.json").read_text(encoding="utf-8"))
    assert set(surface["experimental_commands"]) == TOP_LEVEL
    for key in (
        "public_stable_front_door_commands",
        "tier_a_contract_commands",
        "tier_b_contract_commands",
        "best_effort_compatibility_commands",
    ):
        assert set(surface[key]) & TOP_LEVEL == set(), key
