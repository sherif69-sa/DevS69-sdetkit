"""The agent templates tell an agent only what the CLI takes.

`docs/templates/` shows the instruction files `sdetkit experimental cockpit --init-agent` writes
into a repository (CLAUDE.md, AGENTS.md, .mcp.json). An agent runs what they say. So every
`python -m sdetkit ...` line in them goes through the real CLI here, and its own argument parser
must take the line without a warning: no usage error, no experimental stamp, no deprecation
line. The line is parsed only: the command stops where it would start to run.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shlex
import sys
from pathlib import Path

import pytest

from sdetkit import cli, cockpit, mcp_server

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "docs" / "templates"

# `python -m sdetkit <rest>`: to the end of the line, or to the backtick that closes a code span.
COMMAND = re.compile(r"python3? -m sdetkit(?![\w.])([^`\n]*)")
# Shell syntax that ends the command on its line.
_SHELL_ENDS = frozenset({"|", "||", "&&", ";", "&", ">", ">>", "<", "2>"})
# Every way a command hands its arguments to argparse.
_ENTRY_POINTS = (
    "parse_args",
    "parse_known_args",
    "parse_intermixed_args",
    "parse_known_intermixed_args",
)


class _Parsed(BaseException):
    """Raised in place of running the command: its parser took the arguments.

    Like SystemExit it is no Exception, so a command's own `except Exception` cannot catch it
    and go on to run.
    """

    def __init__(self, left_over: list[str]) -> None:
        super().__init__("parsed")
        self.left_over = left_over


def _command_lines(text: str) -> list[str]:
    """What follows `python -m sdetkit` in each command line of ``text``."""

    return [match.group(1).strip() for match in COMMAND.finditer(text)]


def _refusal(command: str) -> str | None:
    """Why the CLI does not take `python -m sdetkit <command>` as it is, or None when it does.

    The real dispatcher runs, down to the command's own parser. Each argparse entry point is
    replaced for the call: it parses for real, then raises instead of returning, so a line the
    parser takes ends there and nothing runs. A line it refuses ends in argparse's own exit.
    """

    try:
        argv = shlex.split(command, comments=True)
    except ValueError as exc:
        return f"not a command line: {exc}"
    for index, token in enumerate(argv):
        if token in _SHELL_ENDS:
            argv = argv[:index]
            break

    depth = 0

    def stop_after(real):
        def parse(self, args=None, namespace=None):
            nonlocal depth
            depth += 1
            try:
                result = real(self, args, namespace)
            finally:
                depth -= 1
            if depth:
                # One parser inside another: a subcommand's, or parse_args' own inner call.
                return result
            raise _Parsed(list(result[1]) if isinstance(result, tuple) else [])

        return parse

    stderr = io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        for name in _ENTRY_POINTS:
            patch.setattr(
                argparse.ArgumentParser, name, stop_after(getattr(argparse.ArgumentParser, name))
            )
        patch.setattr(sys, "argv", ["sdetkit", *argv])
        try:
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(argv)
        except _Parsed as parsed:
            if parsed.left_over:
                # Arguments the command passes on to something this check cannot follow.
                return f"its parser does not read: {' '.join(parsed.left_over)}"
            said = stderr.getvalue().strip()
            return said.splitlines()[0] if said else None
        except SystemExit as exit_:
            if exit_.code in (0, None):
                return None  # argparse printed --help or --version while parsing
            said = stderr.getvalue().strip()
            return said.splitlines()[-1] if said else f"exit code {exit_.code}"
    said = stderr.getvalue().strip()
    return said.splitlines()[-1] if said else f"returned {code} and no parser read its arguments"


def _sources() -> dict[str, str]:
    """Each template's text: the pages under docs/templates, and what --init-agent writes."""

    sources = {
        f"docs/templates/{path.name}": path.read_text(encoding="utf-8")
        for path in sorted(TEMPLATES.glob("*.md"))
    }
    for name, text in cockpit.render_agent_templates().items():
        if not name.endswith(".json"):
            sources[f"--init-agent {name}"] = text
    return sources


_COMMANDS = [
    pytest.param(command, id=f"{source}: {command}")
    for source, text in _sources().items()
    for command in _command_lines(text)
]


@pytest.mark.parametrize("command", _COMMANDS)
def test_the_cli_takes_every_command_a_template_names(command: str) -> None:
    assert _refusal(command) is None, f"python -m sdetkit {command}"


def test_every_template_names_commands_so_the_check_has_something_to_check() -> None:
    assert {"AGENTS.md", "CLAUDE.md"} <= {path.name for path in TEMPLATES.glob("*.md")}
    for source, text in _sources().items():
        assert _command_lines(text), f"{source} names no `python -m sdetkit` command"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        # The line the templates had: verify change needs to be told what to verify.
        ("verify change", "one of the arguments --patch --head --working-tree --pr is required"),
        ("gate fast --no-such-flag", "unrecognized arguments: --no-such-flag"),
        ("gate", "the following arguments are required"),
        ("", "the following arguments are required: command"),
        ("no-such-command", "invalid choice: 'no-such-command'"),
        ("verify", "expected a subcommand"),
        # Experimental under either name, and an experimental subcommand of a command that stays.
        ("auto-fix --apply", "experimental: `sdetkit auto-fix`"),
        ("cockpit", "experimental: `sdetkit cockpit`"),
        ("experimental cockpit", "experimental: `sdetkit cockpit`"),
        ("verify mutation", "experimental: `sdetkit verify mutation`"),
        # An old name that goes in the next release.
        ("heal", "deprecated: `sdetkit heal`"),
    ],
)
def test_the_check_refuses_what_the_cli_refuses_or_warns_about(command: str, reason: str) -> None:
    refusal = _refusal(command)

    assert refusal is not None and reason in refusal, refusal


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        # `verify` prints its own help and returns: no parser read the line.
        ("verify --help", "no parser read its arguments"),
        ("gate fast 'unclosed", "not a command line"),
    ],
)
def test_the_check_vouches_only_for_a_line_a_parser_read(command: str, reason: str) -> None:
    refusal = _refusal(command)

    assert refusal is not None and reason in refusal, refusal


@pytest.mark.parametrize(
    "command",
    [
        "gate fast",
        "gate fast --format json --stable-json --out build/gate-fast.json",
        "gate fast | tee gate.log",
        "gate fast  # the project's own checks",
        "verify change --working-tree",
        "verify change --working-tree --mutate",
        "attack --profile release",
        "doctor --format json --out build/doctor.json",
        "mcp",
        "gate fast --help",
    ],
)
def test_the_check_takes_what_the_cli_takes(command: str) -> None:
    assert _refusal(command) is None


def test_parsing_a_command_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # `gate fast --out` writes its report when it runs, and `gate baseline write` makes the
    # snapshot folder before the gate's own parser sees a thing.
    monkeypatch.chdir(tmp_path)

    assert _refusal("gate fast --format json --out report.json") is None
    assert _refusal("gate baseline write") is None

    assert list(tmp_path.iterdir()) == []
    assert tuple(capfd.readouterr()) == ("", "")


def test_command_lines_are_read_from_code_blocks_and_code_spans() -> None:
    text = (
        "1. **Gate:**\n"
        "   ```bash\n"
        "   python -m sdetkit gate fast\n"
        "   ```\n"
        "Then `python -m sdetkit verify change --working-tree` before you commit.\n"
        "The module `python -m sdetkit.flake_hunter` is not the CLI. Neither `sdetkit mcp`, "
        "`python -m pytest -q` nor `pip install sdetkit` is a line this check reads.\n"
    )

    assert _command_lines(text) == ["gate fast", "verify change --working-tree"]
    assert _command_lines("    python3 -m sdetkit doctor --format json\n") == [
        "doctor --format json"
    ]
    # With nothing after it the CLI has no command to run: that is a line too, and refused.
    assert _command_lines("Run `python -m sdetkit`.") == [""]


@pytest.mark.parametrize("name", ["CLAUDE.md", "AGENTS.md"])
def test_the_docs_show_the_files_init_agent_writes(name: str) -> None:
    written = cockpit.render_agent_templates()[name]

    assert (TEMPLATES / name).read_text(encoding="utf-8") == written


def test_the_mcp_registration_starts_a_command_the_cli_takes() -> None:
    shown = json.loads((TEMPLATES / "mcp.json").read_text(encoding="utf-8"))
    written = json.loads(cockpit.render_agent_templates()[".mcp.json"])

    assert shown == written
    [server] = written["mcpServers"].values()
    assert [server["command"], *server["args"][:2]] == ["python", "-m", "sdetkit"]
    assert _refusal(shlex.join(server["args"][2:])) is None


def test_the_templates_name_only_mcp_tools_the_server_serves() -> None:
    served = {str(tool["name"]) for tool in mcp_server.TOOLS}

    for source, text in _sources().items():
        # A lower-case code span with an underscore is how the templates write a tool's name.
        named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", text))
        assert named, f"{source} names no MCP tool"
        assert named <= served, f"{source} names {sorted(named - served)}"


def test_the_templates_name_neither_run_mutation_nor_auto_fix() -> None:
    # The MCP faces of two experimental commands: `run_mutation` runs `verify mutation`, and
    # `auto_fix` is the engine of `auto-fix`. The tool list does not mark experimental tools
    # yet, so the two the templates used to name are named here.
    assert {"verify mutation", "auto-fix"} <= cli.EXPERIMENTAL

    for source, text in _sources().items():
        for tool in ("run_mutation", "auto_fix"):
            assert f"`{tool}`" not in text, f"{source} names {tool}"
