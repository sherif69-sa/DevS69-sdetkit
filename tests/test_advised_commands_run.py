"""Every command `sdetkit advise` prints is one sdetkit accepts.

The advisor printed `sdetkit auto-fix --rule freeze-clock` and `--target ... --rule
isolate-env`, `chaos --iterations 10`, `doctor --ops-validity`, `quarantine audit
--prune-zombies`, `quarantine shadow` and `investigate failure` without its `--log`.
Seven of its ten commands failed, and `auto-fix --rule freeze-clock` was worse than an
error: the unknown rule selected no check, so auto-fix reported a clean tree.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from sdetkit import auto_fix, cli, investigate, mcp_server
from sdetkit.mcp_server import ToolError


class _Parsed(Exception):
    """Raised once a command's own parser has accepted it, before anything runs."""


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> Any:
    original = argparse.ArgumentParser.parse_args

    def parse_then_stop(self: argparse.ArgumentParser, *args: Any, **kwargs: Any) -> Any:
        original(self, *args, **kwargs)
        raise _Parsed

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", parse_then_stop)

    def check(command: str) -> bool:
        argv = shlex.split(command)
        assert argv[0] == "sdetkit", command
        # Some dispatchers route on sys.argv, so it reads as it would from a shell.
        monkeypatch.setattr(sys, "argv", argv)
        try:
            cli.main(argv[1:])
        except _Parsed:
            return True
        except SystemExit:
            return False  # argparse refused it
        return False  # a dispatcher refused it without parsing

    return check


def _advised_commands(tmp_path: Path) -> dict[str, str]:
    """Run the advisor on inputs that reach each of its suggestions."""

    commands: dict[str, str] = {}

    logs = tmp_path / "logs root"
    (logs / "ci logs").mkdir(parents=True)
    summary = "FAILED tests/test_a.py::test_a - "
    log_texts = {
        "race": summary + "ConnectionRefusedError: [Errno 111]\n",
        "migration": summary + "OperationalError: no such column: user_id\n",
        "config": (
            '>       url = os.environ["DATABASE_URL"]\n'
            "E       KeyError: 'DATABASE_URL'\n" + summary + "KeyError: 'DATABASE_URL'\n"
        ),
        "assertion": summary + "AssertionError: assert 1 == 2\n",
        "failure": summary + "ValueError: bad input\n",
        "unknown": "the job failed",
    }
    for name, text in log_texts.items():
        log = logs / "ci logs" / f"{name}.log"
        log.write_text(text, encoding="utf-8")
        report = investigate.run_operational_advisor(logs, log_path=log)
        [suggestion] = report["suggestions"]
        commands[f"log:{name}"] = suggestion["exact_command"]

    smells = tmp_path / "smells"
    (smells / "tests").mkdir(parents=True)
    (smells / "tests" / "test_smells.py").write_text(
        "import os\nimport socket\nimport time\n\n\n"
        "def test_it():\n"
        "    os.environ['X'] = '1'\n"
        "    time.sleep(0.1)\n"
        "    socket.socket()\n",
        encoding="utf-8",
    )
    for suggestion in investigate.run_operational_advisor(smells)["suggestions"]:
        commands[f"smell:{suggestion['category']}"] = suggestion["exact_command"]

    for state, ttl in (("expired", 0), ("active", 7)):
        root = tmp_path / f"quarantine-{state}"
        (root / ".sdetkit").mkdir(parents=True)
        (root / ".sdetkit" / "quarantine.json").write_text(
            json.dumps({"tests": {"tests/test_x.py::test_y": {"ttl_days": ttl}}}),
            encoding="utf-8",
        )
        [suggestion] = investigate.run_operational_advisor(root)["suggestions"]
        commands[f"quarantine:{state}"] = suggestion["exact_command"]

    return commands


def test_the_advisor_reaches_every_suggestion(tmp_path: Path) -> None:
    commands = _advised_commands(tmp_path)

    assert sorted(commands) == [
        "log:assertion",
        "log:config",
        "log:failure",
        "log:migration",
        "log:race",
        "log:unknown",
        "quarantine:active",
        "quarantine:expired",
        "smell:CONCURRENCY_RACE",
        "smell:ENV_POLLUTION",
        "smell:UNMOCKED_CLOCK_FLAKE",
    ]
    # The log's own path, quoted because it has a space, so the command opens it.
    assert commands["log:unknown"] == "sdetkit investigate failure --log 'ci logs/unknown.log'"


def test_every_advised_command_is_accepted_by_sdetkit(tmp_path: Path, parses: Any) -> None:
    commands = _advised_commands(tmp_path)

    refused = {name: command for name, command in commands.items() if not parses(command)}

    assert refused == {}


@pytest.mark.parametrize(
    "command",
    [
        "sdetkit auto-fix --target tests/test_x.py --rule isolate-env",
        "sdetkit chaos --iterations 10",
        "sdetkit doctor --ops-validity",
        "sdetkit quarantine audit --prune-zombies",
        "sdetkit quarantine shadow",
        "sdetkit investigate failure",
    ],
)
def test_the_check_refuses_the_commands_the_advisor_used_to_print(
    command: str, parses: Any
) -> None:
    assert not parses(command)


@pytest.mark.parametrize("flag", ["--rules", "--rule"])
@pytest.mark.parametrize("entry", [[], ["heal"]])
def test_auto_fix_refuses_an_unknown_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str, entry: list[str]
) -> None:
    (tmp_path / "mod.py").write_text("import os\n", encoding="utf-8")

    rc = auto_fix.main([*entry, "--repo-root", str(tmp_path), flag, "freeze-clock"])

    # Not "Working tree is clean": the rule selected no check, so nothing was looked at.
    captured = capsys.readouterr()
    assert rc == 2
    assert "clean" not in captured.out.lower()
    assert "unknown rule(s): freeze-clock; choose from: all, format, imports" in captured.err


def test_parse_rules_accepts_known_rules_in_any_case() -> None:
    assert auto_fix.parse_rules("Format, lint,,") == ["format", "lint"]
    assert auto_fix.parse_rules("") == []
    with pytest.raises(ValueError, match="unknown rule\\(s\\): isolate-env, ephemeral-port"):
        auto_fix.parse_rules("format,isolate-env,ephemeral-port")


def test_the_mcp_auto_fix_tool_names_an_unknown_rule(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="unknown rule\\(s\\): freeze-clock; choose from: all"):
        mcp_server.auto_fix_tool({"rules": ["format", "freeze-clock"]}, cwd=tmp_path, timeout=60)
