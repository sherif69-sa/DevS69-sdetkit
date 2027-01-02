"""`sdetkit attack`: the front door (PRODUCT_PLAN.md 2.3, 3.6, 3.7).

It runs every registered lane that applies, merges their records by the rule of plan 3.3 into
one `sdetkit.verdict.v1` verdict (`lanes.extend_verdict`), and writes one report:

1. the verdict;
2. the problems ranked by risk (blocker, major, minor), each with its evidence, fix and verify
   command;
3. not tested: each lane that could not run here, why, and its setup command;
4. bugs the tests would not catch: the surviving mutants.

It is an orchestrator: every check is a lane's. Exit codes are `verify change`'s: 0 SHIP,
1 REVIEW, 2 NO_SHIP or NOT_RUN.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .. import lanes
from ..verdict import NO_SHIP, NOT_RUN, REVIEW, SHIP, build_verdict

EXIT_CODES = {SHIP: 0, REVIEW: 1, NO_SHIP: 2, NOT_RUN: 2}
PROFILES = ("default", "release")
# The lanes a release needs (plan 3.9, rule 2): every repository-level lane. `ci_failure` needs a
# log, and `running_app` and `database` are built when a customer asks (plan 3.1).
RELEASE_LANES = (
    "project_checks",
    "test_strength",
    "test_integrity",
    "flakiness",
    "code_security",
    "dependencies",
    "install",
    "repo_health",
)
_NOT_BUILT = "the release profile needs this lane, and it is not built yet"
_ASKED_NOT_BUILT = "--lane asked for this lane, and it is not built yet"
_SKIPPED = "the release profile needs this lane, and --skip-lane left it out"
_UPGRADE = "python -m pip install --upgrade sdetkit"
_SEVERITY_ORDER = ("blocker", "major", "minor")
# A sentence ends in `.`, `!` or `?` straight after a word, a bracket, a quote or a code span.
# A path does not, so `pip install .` and `go test ./...` stay commands.
_SENTENCE_END = re.compile(r"""[\w)\]"'`][.!?]$""")
# Outside a code span, `<` before a letter, `/`, `!` or `?` opens an HTML tag to a Markdown
# reader, and GitHub drops the tag: "Add timeout=<seconds> argument." read "Add timeout=
# argument.". A backslash keeps the `<` as it is written.
_TAG_START = re.compile(r"<(?=[A-Za-z/!?])")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sdetkit attack",
        description=(
            "Run every check that applies to the project and write one verdict: "
            "SHIP, REVIEW, NOT_RUN or NO_SHIP."
        ),
    )
    parser.add_argument("--root", default=".", help="The project to check (default: .).")
    parser.add_argument(
        "--lane",
        action="append",
        default=[],
        help=f"Run only this lane (repeatable): {', '.join(lanes.LANE_IDS)}.",
    )
    parser.add_argument(
        "--skip-lane",
        action="append",
        default=[],
        help=(
            "Leave this lane out (repeatable), for example test_strength on a suite too slow to "
            "mutate on every change. The report lists it as skipped; the release profile reads "
            "a skipped lane it needs as not tested."
        ),
    )
    parser.add_argument(
        "--profile",
        choices=PROFILES,
        default="default",
        help=(
            "release: no SHIP unless every lane a release needs ran; a lane that is not built "
            "yet, or that checked only part of what it covers (code security when it could not "
            "read the git history, as on a shallow clone), reads as not tested (default: what "
            "the built lanes found)."
        ),
    )
    consent = parser.add_mutually_exclusive_group()
    consent.add_argument(
        "--online-advisories",
        action="store_true",
        help="Send pinned dependency names and versions to OSV only. Without a complete lookup the release profile reports unchecked pins as not tested.",
    )
    consent.add_argument(
        "--online",
        action="store_true",
        help=(
            "Let the lanes use the network: code security looks up every pinned dependency's "
            "known vulnerabilities in OSV and the dependency audit checks unknown licenses with deps.dev."
        ),
    )
    parser.add_argument("--format", choices=["text", "md", "json"], default="text")
    parser.add_argument("--out", default="", help="Write the report to this file.")
    parser.add_argument(
        "--evidence-dir",
        default="",
        help="Keep the lanes' evidence here (default: the project's folder in the user's cache).",
    )
    return parser


def _register_builtin_lanes() -> None:
    import sdetkit.front_door  # noqa: F401  (importing the package registers the lanes)


def _not_built(lane_id: str, evidence_dir: Path, reason: str = _NOT_BUILT) -> dict[str, Any]:
    setup = (
        _UPGRADE if reason in (_NOT_BUILT, _ASKED_NOT_BUILT) else f"sdetkit attack --lane {lane_id}"
    )
    return lanes.build_lane(
        lane=lane_id,
        status=lanes.LANE_NOT_RUN,
        engine={"name": "sdetkit", "version": None, "installed": True, "install_command": _UPGRADE},
        evidence_dir=evidence_dir,
        not_run_reason=reason,
        setup_command=setup,
    )


def build_report(
    root: Path,
    *,
    only: Sequence[str] = (),
    skip: Sequence[str] = (),
    evidence_dir: Path | None = None,
    profile: str = "default",
    online_advisories: bool = False,
    online_licenses: bool = False,
) -> dict[str, Any]:
    """The front door's verdict for the project at ``root``.

    With ``profile="release"``, each lane a release needs that is not built yet is not tested,
    so the verdict cannot read SHIP (plan 3.9, rule 2). Each lane is told the profile, so one
    that checked only part of what it covers reads `not_run` there too.
    """

    from . import strength

    _register_builtin_lanes()
    skipped = [lane_id for lane_id in lanes.LANES if lane_id in set(skip)]
    chosen = [lane_id for lane_id in (only or lanes.LANES) if lane_id not in set(skip)]
    result = lanes.run_lanes(
        root,
        evidence_root=evidence_dir,
        only=chosen,
        profile=profile,
        online_advisories=online_advisories,
        online_licenses=online_licenses,
    )
    records = list(result.records)
    from ..state_dir import project_state_dir

    base_dir = evidence_dir or project_state_dir(root.resolve()) / "lanes"
    # A lane asked for by --lane that is not built yet (ci_failure, running_app, database) is
    # not tested, in every profile: it never just disappears from the report.
    for lane_id in dict.fromkeys(chosen):
        if lane_id not in lanes.LANES and lane_id not in RELEASE_LANES:
            records.append(_not_built(lane_id, base_dir / lane_id, _ASKED_NOT_BUILT))
    if profile == "release":
        from .dependencies import require_advisory_evidence

        require_advisory_evidence(root.resolve(), records)
        wanted = set(only) if only else set(RELEASE_LANES)
        for lane_id in RELEASE_LANES:
            if lane_id not in wanted:
                continue
            if lane_id not in lanes.LANES:
                records.append(_not_built(lane_id, base_dir / lane_id))
            elif lane_id in skipped:
                records.append(_not_built(lane_id, base_dir / lane_id, _SKIPPED))
    if records:
        base = build_verdict(source="attack", decision=SHIP, reasons=[], next_action="")
    else:
        # No lane ran: nothing was checked, so nothing can read SHIP (plan 3.9, rule 1).
        named = ", ".join(result.not_applicable) or "no lane"
        base = build_verdict(
            source="attack",
            decision=NOT_RUN,
            reasons=[f"no lane ran: {named} did not apply to this project"],
            # Asked for some lanes: run them all. Asked for all: there is nothing to check yet.
            next_action="python -m sdetkit attack" if only else "",
        )
    verdict = lanes.extend_verdict(base, records, strength.surviving_mutants(records))
    verdict["not_applicable"] = list(result.not_applicable)
    verdict["skipped"] = skipped
    verdict["profile"] = profile
    verdict["root"] = str(root.resolve())
    return verdict


def _is_command(text: str) -> bool:
    """True for one line to type (`npm ci`), False for a sentence that says what to do."""

    if not text or "\n" in text:
        return False
    first = text.split(maxsplit=1)[0]
    # A sentence begins with a capital. So do `PYTHONPATH=src python ...` and
    # `C:\venv\Scripts\python.exe ...`: the `=` or the path separator in the first word
    # tells them apart.
    begins_a_sentence = first[0].isupper() and not set(first) & set("=/\\")
    return not begins_a_sentence and not _SENTENCE_END.search(text)


def _code(text: str) -> str:
    """``text`` as one Markdown code span.

    The fence is one backtick longer than the longest run of backticks in the text, so none of
    them ends the span; a space keeps a backtick at either end apart from the fence.
    """

    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _prose(text: str) -> str:
    """``text`` as written: its code spans as they are, and no `<` outside them opens a tag."""

    runs = list(re.finditer("`+", text))
    parts: list[str] = []
    start = index = 0
    while index < len(runs):
        opening = runs[index]
        # A run of backticks opens a code span only when a later run of the same length closes it.
        closing = next(
            (at for at in range(index + 1, len(runs)) if len(runs[at][0]) == len(opening[0])),
            None,
        )
        if closing is None:
            index += 1
            continue
        parts.append(_TAG_START.sub(r"\\<", text[start : opening.start()]))
        parts.append(text[opening.start() : runs[closing].end()])
        start = runs[closing].end()
        index = closing + 1
    parts.append(_TAG_START.sub(r"\\<", text[start:]))
    return "".join(parts)


def _shown(value: object) -> str:
    """A command in a code span, to copy; a sentence as written, with the code spans it has."""

    text = str(value).strip()
    return _code(text) if _is_command(text) else _prose(text)


def _location(finding: Mapping[str, Any]) -> str:
    location = finding.get("location") or {}
    if location.get("file"):
        return f"{location['file']}:{location.get('line', 1)}"
    if location.get("package"):
        return f"{location['package']} {location.get('version', '')}".strip()
    return _code(str(location.get("command", "")))


def _problems(verdict: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    items = [
        (str(record.get("lane")), finding)
        for record in verdict.get("lanes") or []
        for finding in record.get("findings") or []
        if isinstance(finding, Mapping)
    ]
    rank = {severity: index for index, severity in enumerate(_SEVERITY_ORDER)}
    return sorted(items, key=lambda item: rank.get(str(item[1].get("severity")), len(rank)))


def render_markdown(verdict: Mapping[str, Any]) -> str:
    lines = [f"# SDETKit attack: {verdict.get('decision')}", ""]
    for reason in (verdict.get("reasons") or [])[:5]:
        lines.append(f"- {reason}")
    if verdict.get("next_action"):
        lines.append(f"- next: {_shown(verdict['next_action'])}")
    lines.extend(["", "## Problems", ""])
    problems = _problems(verdict)
    if not problems:
        lines.append("No problem found by the lanes that ran.")
    for severity in _SEVERITY_ORDER:
        group = [item for item in problems if item[1].get("severity") == severity]
        if not group:
            continue
        lines.extend([f"### {severity.capitalize()} ({len(group)})", ""])
        for lane_id, finding in group:
            lines.append(f"- **{lane_id}**: {finding.get('message')} ({_location(finding)})")
            lines.append(f"  - evidence: {str(finding.get('evidence'))[:300]}")
            if finding.get("fix"):
                lines.append(f"  - fix: {_prose(str(finding['fix']))}")
            if finding.get("verify"):
                lines.append(f"  - verify: {_shown(finding['verify'])}")
        lines.append("")
    lines.extend(["## Not tested", ""])
    not_tested = verdict.get("not_tested") or []
    for item in not_tested:
        lines.append(f"- **{item.get('lane')}**: {item.get('reason')}")
        lines.append(f"  - set it up: {_shown(item.get('setup_command'))}")
    if not not_tested:
        lines.append("Every lane that applies ran.")
    if verdict.get("not_applicable"):
        lines.append(f"- did not apply here: {', '.join(verdict['not_applicable'])}")
    if verdict.get("skipped"):
        lines.append(f"- skipped with --skip-lane: {', '.join(verdict['skipped'])}")
    lines.extend(["", "## Bugs your tests would not catch", ""])
    mutants = verdict.get("surviving_mutants") or []
    for mutant in mutants:
        lines.append(
            f"- {mutant.get('file')}:{mutant.get('line')}: {mutant.get('description', '')}"
        )
    strength_ran = any(
        lane.get("lane") == "test_strength"
        and lane.get("status") in (lanes.PASSED, lanes.LANE_REVIEW)
        for lane in verdict.get("lanes") or []
    )
    if not mutants and strength_ran:
        lines.append("The tests failed on every mutant of the change.")
    elif not mutants:
        lines.append("No surviving mutant was reported (the test-strength lane did not run).")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    unknown = [
        lane_id for lane_id in [*args.lane, *args.skip_lane] if lane_id not in lanes.LANE_IDS
    ]
    if unknown:
        sys.stderr.write(
            f"attack: unknown lane(s) {', '.join(unknown)}; choose from {', '.join(lanes.LANE_IDS)}\n"
        )
        return 2
    root = Path(args.root)
    if not root.is_dir():
        sys.stderr.write(f"attack: no such folder: {root}\n")
        return 2
    verdict = build_report(
        root,
        only=args.lane,
        skip=args.skip_lane,
        evidence_dir=Path(args.evidence_dir) if args.evidence_dir else None,
        profile=args.profile,
        online_advisories=args.online or args.online_advisories,
        online_licenses=args.online,
    )
    if args.format == "json":
        rendered = json.dumps(verdict, indent=2, sort_keys=True) + "\n"
    else:
        rendered = render_markdown(verdict)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return EXIT_CODES.get(str(verdict.get("decision")), 2)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
