"""Every stable command and every built lane has a published page.

A stable command is one `python -m sdetkit --help` lists: in `COMMANDS`, not experimental and
not a deprecated name. Each needs a row in the command reference of `docs/cli.md` that links a
page the site publishes (in mkdocs.yml's nav), or a section of `docs/cli.md` itself. The row is
the rule, not a page named after the command: `docs/security.md` is about hardening this
repository, not the `security` command.

Each lane `sdetkit attack` runs needs a section in `docs/lanes.md` whose anchor is its lane id,
and the lane ids with no engine yet are the ones listed under "Not built yet".

Both lists come from the code (`sdetkit.cli`, `sdetkit.lanes`), so a new stable command or a new
lane without its documentation fails here.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path

import yaml

import sdetkit.front_door  # noqa: F401  (importing the package registers the built lanes)
from sdetkit import lanes
from sdetkit.cli import COMMANDS, DEPRECATED_ALIASES, EXPERIMENTAL

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
CLI_PAGE = "cli.md"
LANES_PAGE = "lanes.md"
REFERENCE_START = "## Command reference"
REFERENCE_END = "### Subcommand groups"
NOT_BUILT = "Not built yet"

_FENCE = re.compile(r"(?ms)^```.*?^```[^\n]*$")
_HEADING = re.compile(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_EXPLICIT_ID = re.compile(r"\{[^}]*#([^\s}]+)[^}]*\}\s*$")
_ROW = re.compile(r"(?m)^\|\s*`([^`]+)`\s*\|(.*)$")
_LINK = re.compile(r"\[(?:[^\]\\]|\\.)*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_CODE = re.compile(r"`([^`\n]+)`")


def stable_commands() -> list[str]:
    return [
        name for name in COMMANDS if name not in EXPERIMENTAL and name not in DEPRECATED_ALIASES
    ]


def built_lanes() -> list[str]:
    return [lane_id for lane_id in lanes.LANE_IDS if lane_id in lanes.LANES]


def unbuilt_lanes() -> list[str]:
    return [lane_id for lane_id in lanes.LANE_IDS if lane_id not in lanes.LANES]


def published_pages() -> set[str]:
    """The pages mkdocs.yml's nav publishes, as paths under docs/."""

    # mkdocs.yml uses !!python/name tags; drop them so the config loads safely.
    text = re.sub(r"!!python/[a-z]+:", "", (ROOT / "mkdocs.yml").read_text(encoding="utf-8"))
    pages: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, str):
            if node.endswith(".md"):
                pages.add(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)

    walk(yaml.safe_load(text).get("nav", []))
    return pages


def slugify(text: str) -> str:
    """The anchor mkdocs gives a heading (Python-Markdown's default `toc` slugify)."""

    text = _LINK.sub(lambda match: match.group(0)[1 : match.group(0).index("](")], text)
    text = text.replace("`", "")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


def anchors(markdown: str) -> set[str]:
    """The anchors of a page's headings: an explicit `{#id}`, else the heading's slug."""

    found: set[str] = set()
    for _level, title in _HEADING.findall(_FENCE.sub("", markdown)):
        explicit = _EXPLICIT_ID.search(title)
        found.add(explicit.group(1) if explicit else slugify(title))
    return found


def _section(markdown: str, start: str, end: str | None) -> str:
    if start not in markdown:
        return ""
    body = markdown.split(start, 1)[1]
    return body.split(end, 1)[0] if end and end in body else body


def link_problems(
    target: str, page: str, pages: Mapping[str, str], published: Iterable[str]
) -> list[str]:
    """What is wrong with one link from ``page`` (empty when it resolves to a published page)."""

    if re.match(r"[a-z][a-z0-9+.-]*:", target):
        return [f"{target} is not a page of this site"]
    path, _, fragment = target.partition("#")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(page), path)) if path else page
    if resolved not in pages:
        return [f"{target} names no page under docs/"]
    if resolved not in set(published):
        return [f"{target} is not in mkdocs.yml's nav"]
    if fragment and fragment not in anchors(pages[resolved]):
        return [f"{target}: {resolved} has no heading with the anchor #{fragment}"]
    return []


def command_problems(
    commands: Iterable[str], pages: Mapping[str, str], published: Iterable[str]
) -> list[str]:
    """Each stable command without a command reference row in cli.md that links its page."""

    reference = _section(pages.get(CLI_PAGE, ""), REFERENCE_START, REFERENCE_END)
    rows: dict[str, list[str]] = {}
    for name, rest in _ROW.findall(reference):
        rows.setdefault(name.strip(), []).append(rest)
    problems: list[str] = []
    for command in commands:
        if command not in rows:
            problems.append(f"`{command}`: no row in the command reference of docs/{CLI_PAGE}")
            continue
        targets = [target for rest in rows[command] for target in _LINK.findall(rest)]
        if not targets:
            problems.append(f"`{command}`: its row in docs/{CLI_PAGE} links no page")
        for target in targets:
            problems.extend(
                f"`{command}`: {problem}"
                for problem in link_problems(target, CLI_PAGE, pages, published)
            )
    return problems


def lane_problems(markdown: str, built: Iterable[str], unbuilt: Iterable[str]) -> list[str]:
    """Each built lane without a section anchored by its id, and a wrong "Not built yet" list."""

    found = anchors(markdown)
    problems = [
        f"{lane_id}: no section anchored #{lane_id} in docs/{LANES_PAGE}"
        for lane_id in built
        if lane_id not in found
    ]
    heading = next(
        (line for line in markdown.splitlines() if line.startswith("#") and NOT_BUILT in line),
        None,
    )
    if heading is None:
        return [*problems, f'docs/{LANES_PAGE} has no "{NOT_BUILT}" section']
    level = len(heading) - len(heading.lstrip("#"))
    body = markdown.split(heading, 1)[1]
    following = re.search(rf"(?m)^#{{1,{level}}}[ \t]", body)
    listed = set(_CODE.findall(body[: following.start()] if following else body))
    problems.extend(
        f'{lane_id}: has no engine yet and is not listed under "{NOT_BUILT}"'
        for lane_id in unbuilt
        if lane_id not in listed
    )
    problems.extend(
        f'{lane_id}: is built, and listed under "{NOT_BUILT}"'
        for lane_id in built
        if lane_id in listed
    )
    return problems


def _pages() -> dict[str, str]:
    return {
        path.relative_to(DOCS).as_posix(): path.read_text(encoding="utf-8")
        for path in DOCS.rglob("*.md")
    }


def test_every_stable_command_has_a_row_in_the_cli_reference_that_links_its_page() -> None:
    assert stable_commands(), "no stable command found in sdetkit.cli"
    assert command_problems(stable_commands(), _pages(), published_pages()) == []


def test_every_built_lane_has_a_section_in_the_lanes_page() -> None:
    assert built_lanes(), "no lane is registered: importing sdetkit.front_door registers them"
    markdown = (DOCS / LANES_PAGE).read_text(encoding="utf-8")
    assert lane_problems(markdown, built_lanes(), unbuilt_lanes()) == []
    assert LANES_PAGE in published_pages()


def test_the_command_check_catches_a_missing_row_link_or_page() -> None:
    cli = (
        "# CLI reference\n\n## Command reference\n\n| Command | What it does |\n| --- | --- |\n"
        "| `gate` | Run the gate. See [Gate](#the-gate) |\n"
        "| `doctor` | Check readiness |\n"
        "| `mcp` | Serve tools. See [MCP](mcp.md) |\n"
        "| `security` | Scan. See [Security](https://example.com/security) |\n"
        "| `attack` | Run every lane. See [attack](attack.md#no-such-section) |\n"
        "\n### Subcommand groups\n\n| `investigate` | Diagnose. See [guide](guide.md) |\n"
        "\n## The gate\n"
    )
    pages = {CLI_PAGE: cli, "mcp.md": "# MCP\n", "attack.md": "# attack\n", "guide.md": "# g\n"}
    published = {CLI_PAGE, "attack.md", "guide.md"}

    problems = command_problems(
        ["gate", "doctor", "mcp", "security", "attack", "investigate", "flake-hunter"],
        pages,
        published,
    )

    assert problems == [
        "`doctor`: its row in docs/cli.md links no page",
        "`mcp`: mcp.md is not in mkdocs.yml's nav",
        "`security`: https://example.com/security is not a page of this site",
        "`attack`: attack.md#no-such-section: attack.md has no heading with the anchor "
        "#no-such-section",
        # A row outside the command reference (a subcommand table) does not count.
        "`investigate`: no row in the command reference of docs/cli.md",
        "`flake-hunter`: no row in the command reference of docs/cli.md",
    ]


def test_the_lane_check_catches_a_missing_section_and_a_wrong_not_built_list() -> None:
    markdown = (
        "# Lanes\n\n## project_checks\n\ntext\n\n"
        "```text\n## flakiness\n```\n\n"
        "## The install lane {#install}\n\n"
        "## Not built yet\n\n- `database`\n- `install`\n\n## After\n\n`running_app`\n"
    )

    problems = lane_problems(
        markdown, ["project_checks", "flakiness", "install"], ["running_app", "database"]
    )

    assert problems == [
        # A heading inside a code block is not a section.
        "flakiness: no section anchored #flakiness in docs/lanes.md",
        'running_app: has no engine yet and is not listed under "Not built yet"',
        'install: is built, and listed under "Not built yet"',
    ]
    assert lane_problems("# Lanes\n", [], []) == ['docs/lanes.md has no "Not built yet" section']


def test_slugs_follow_mkdocs() -> None:
    assert slugify("What `gate fast` runs in your repository") == (
        "what-gate-fast-runs-in-your-repository"
    )
    assert slugify("project_checks") == "project_checks"
    assert slugify("Commands it routes to (experimental)") == "commands-it-routes-to-experimental"
    assert slugify("Verdict: `sdetkit.verdict.v1`") == "verdict-sdetkitverdictv1"
