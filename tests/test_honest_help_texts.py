"""Help texts say only what the code does (PRODUCT_PLAN.md 1.11).

Each claim below was checked against its command's code and is not true:
- `mcp` serves more tools than the 8 its help named;
- `release room` writes HTML, JSON or Markdown, never PDF;
- `dev` has `audit`, `fix` and `precommit`, and nothing for an IDE;
- `prune` writes a report and deletes nothing;
- `chaos` adds memory only with `--memory-mb`, which defaults to 0;
- `ship` audits outbound traffic during the run only with `--offline-strict`, and it does not
  isolate the run;
- `shadow` reruns the tests under a few environment-variable profiles;
- `provenance` audits lockfiles and licenses, and writes no SBOM;
- `replay` reruns with the recorded seed, which cannot promise the same result.
"""

from __future__ import annotations

import contextlib
import io
import re

import pytest

from sdetkit import cli, mcp_server

FALSE_CLAIMS = {
    "mcp": ["8 native tools"],
    "release room": ["PDF"],
    "dev": ["IDE"],
    "prune": ["and prune"],
    "chaos": ["memory pressure"],
    "ship": ["air-gap", "isolation"],
    "shadow": ["Autonomous", "multi-environment"],
    "provenance": ["SBOM"],
    "replay": ["Deterministically", "deterministic"],
}


def _texts(name: str) -> list[str]:
    """The command's line in the main help or its group's help, and its own description."""

    texts = []
    if name in cli.COMMANDS:
        texts.append(cli.COMMANDS[name].help)
    for group, table in cli.SUBCOMMANDS.items():
        for sub, (_module, text) in table.items():
            if f"{group} {sub}" == name or sub == name:
                texts.append(text)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        with contextlib.suppress(SystemExit):
            cli.main([*name.split(), "--help"])
    # The description: the help's text between the usage block and the first option list.
    blocks = out.getvalue().split("\n\n")
    texts.extend(block for block in blocks[1:2] if not block.lstrip().startswith(("-", "usage")))
    return texts


@pytest.mark.parametrize(("name", "phrases"), sorted(FALSE_CLAIMS.items()))
def test_a_help_text_makes_no_claim_the_code_does_not_keep(name: str, phrases: list[str]) -> None:
    texts = _texts(name)

    assert texts, name
    for text in texts:
        flat = " ".join(text.split())
        for phrase in phrases:
            assert phrase not in flat, (name, flat)


def _audits_without_saying_when(text: str) -> bool:
    """Whether a text says `ship` audits network traffic and does not name `--offline-strict`."""

    flat = " ".join(text.split())
    return "audit" in flat.lower() and "--offline-strict" not in flat


def test_ship_says_it_audits_network_traffic_only_with_offline_strict() -> None:
    # Without --offline-strict, `ship` installs no audit hook and its report reads NOT_AUDITED
    # (`safety_gate.evaluate_ship_gate`), and the MCP tool's `offline_strict` defaults to false.
    texts = _texts("ship")
    served = {tool["name"]: tool for tool in mcp_server.tool_list()}

    assert texts
    assert [text for text in texts if _audits_without_saying_when(text)] == []
    # The MCP tool is described by the command's help line, so it says the same.
    assert not _audits_without_saying_when(served["evaluate_release_ship_gate"]["description"])
    # The check sees the claim, and leaves alone a text that says when or claims no audit.
    assert _audits_without_saying_when("Release gate that audits outbound network traffic")
    assert not _audits_without_saying_when("Release gate; with --offline-strict it audits traffic")
    assert not _audits_without_saying_when("Risk-tiered release gate")


def test_a_tool_count_in_mcp_s_help_is_the_real_one() -> None:
    for text in _texts("mcp"):
        for count in re.findall(r"\b(\d+)\s+(?:native\s+)?tools\b", text):
            assert int(count) == len(mcp_server.TOOLS)


def test_the_mcp_page_lists_every_tool_the_server_serves() -> None:
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "docs" / "mcp.md").read_text(encoding="utf-8")
    table = page.split("<!-- mcp-tools:table:start -->")[1].split("<!-- mcp-tools:table:end -->")[0]
    listed = re.findall(r"(?m)^\| \[`([a-z_]+)`\]", table)

    # The table is written from the served list (scripts/sync_mcp_tools_docs.py), so the page
    # types no number of tools that a new tool would make false.
    assert listed == [tool["name"] for tool in mcp_server.tool_list()]
    assert sorted(listed) == sorted(tool["name"] for tool in mcp_server.TOOLS)
