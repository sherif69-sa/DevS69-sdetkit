"""Write the generated parts of docs/mcp.md from the list `sdetkit mcp` serves (PRODUCT_PLAN.md Q11).

Two parts of the page sit between marker comments: the table of every tool, and the reference
of the experimental tools. Both are written from `sdetkit.mcp_server.tool_list()`, the list an
agent gets from `tools/list`, so the page cannot name a tool the server does not serve, leave
one out, or describe one in other words. `tests/test_mcp_server.py` fails when the committed
page and the served list differ. Regenerate with:

    python scripts/sync_mcp_tools_docs.py
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "mcp.md"
TABLE = ("<!-- mcp-tools:table:start -->", "<!-- mcp-tools:table:end -->")
EXPERIMENTAL = ("<!-- mcp-tools:experimental:start -->", "<!-- mcp-tools:experimental:end -->")


def _server() -> Any:
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from sdetkit import mcp_server

    return mcp_server


def cell(text: str) -> str:
    """The text as one table cell: a pipe or a line break in it would start another one."""

    return " ".join(text.split()).replace("|", "\\|")


def _runs(commands: Sequence[str], joiner: str) -> str:
    return joiner.join(f"`sdetkit {command}`" for command in commands)


def render_table(tools: Sequence[Mapping[str, Any]], commands: Mapping[str, Sequence[str]]) -> str:
    """One row per served tool, in the served order."""

    lines = ["| Tool | Runs | What it does |", "| --- | --- | --- |"]
    for tool in tools:
        name = tool["name"]
        lines.append(
            f"| [`{name}`](#{name}) | {_runs(commands[name], ', ')} | {cell(tool['description'])} |"
        )
    return "\n".join(lines)


def _argument(name: str, schema: Mapping[str, Any], required: bool) -> str:
    text = str(schema.get("description") or schema.get("type") or "")
    values = schema.get("enum") or (schema.get("items") or {}).get("enum")
    if values:
        text = f"{text} One of: {', '.join(f'`{value}`' for value in values)}."
    label = f"`{name}` (required)" if required else f"`{name}`"
    return f"| {label} | {cell(text)} |"


def render_reference(
    tools: Sequence[Mapping[str, Any]], commands: Mapping[str, Sequence[str]]
) -> str:
    """A section per tool: its served description, the command it runs, its arguments."""

    sections = []
    for tool in tools:
        name = tool["name"]
        schema = tool["inputSchema"]
        required = schema.get("required", [])
        lines = [
            f"### `{name}`",
            "",
            tool["description"],
            "",
            f"Runs {_runs(commands[name], ' or ')}.",
        ]
        properties = schema.get("properties", {})
        if properties:
            lines += ["", "| Argument | What it does |", "| --- | --- |"]
            lines += [
                _argument(argument, properties[argument], argument in required)
                for argument in properties
            ]
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _fill(page: str, markers: tuple[str, str], body: str) -> str:
    start, end = markers
    if page.count(start) != 1 or page.count(end) != 1 or page.index(end) < page.index(start):
        raise ValueError(f"docs/mcp.md needs one {start} and, after it, one {end}")
    head, rest = page.split(start)
    tail = rest.split(end)[1]
    # A blank line each side keeps the comment a block of its own for every Markdown renderer.
    middle = f"\n\n{body}\n\n" if body else "\n"
    return f"{head}{start}{middle}{end}{tail}"


def render(page: str) -> str:
    """The page with both generated parts as the server serves them now."""

    server = _server()
    tools = server.tool_list()
    commands = {str(tool["name"]): tuple(tool["commands"]) for tool in server.TOOLS}
    experimental = [
        tool for tool in tools if tool["description"].startswith(server.EXPERIMENTAL_PREFIX)
    ]
    page = _fill(page, TABLE, render_table(tools, commands))
    return _fill(page, EXPERIMENTAL, render_reference(experimental, commands))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sync_mcp_tools_docs.py",
        description="Write the tool table and the experimental tools of docs/mcp.md from the "
        "list `sdetkit mcp` serves.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Change nothing; exit 1 when the page is not what the server serves.",
    )
    args = parser.parse_args(argv)

    page = PAGE.read_text(encoding="utf-8")
    try:
        updated = render(page)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if args.check:
        if updated != page:
            print(
                "docs/mcp.md is not what `sdetkit mcp` serves: "
                "run python scripts/sync_mcp_tools_docs.py",
                file=sys.stderr,
            )
            return 1
        print("docs/mcp.md matches the tools `sdetkit mcp` serves")
        return 0
    if updated != page:
        PAGE.write_text(updated, encoding="utf-8", newline="\n")
        print("updated docs/mcp.md")
    else:
        print("docs/mcp.md is already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
