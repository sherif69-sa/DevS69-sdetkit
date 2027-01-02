"""The field corpus: its file, the records scripts/field_corpus.py makes, and its workflow.

The script itself fetches real repositories and runs their tests, which only the field corpus
workflow does. These tests hold what runs without the network: the corpus file and its
expected records agree, the reports reduce to the record they should, a record that differs
fails, each verdict is the hand-checked one or a declared gap, the page's verdict table is
the one the corpus and the records make, and the workflow runs one read-only job per entry.
tests/test_field_corpus_workflow.py checks when the workflow runs, its overall result
and its weekly issue.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import runpy
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "field_corpus" / "corpus.toml"
PAGE = ROOT / "docs" / "field-corpus.md"
WORKFLOW = ROOT / ".github" / "workflows" / "field-corpus.yml"


def _load_script() -> ModuleType:
    name = "field_corpus_script"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "field_corpus.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is made
    spec.loader.exec_module(module)
    return module


fc = _load_script()


def _plain(text: str) -> str:
    return text


# --- the corpus file and its expected records -------------------------------------------------


def test_every_entry_has_an_expected_record_and_every_record_an_entry() -> None:
    entries = fc.load_corpus(CORPUS)
    expected = {path.stem for path in (CORPUS.parent / "expected").glob("*.json")}

    assert {entry.name for entry in entries} == expected


def test_each_expected_record_is_the_record_of_its_entry() -> None:
    for entry in fc.load_corpus(CORPUS):
        path = fc.expected_path(CORPUS, entry.name)
        record = json.loads(path.read_text(encoding="utf-8"))

        assert record["schema_version"] == fc.SCHEMA_VERSION, path
        assert (record["name"], record["repository"], record["commit"]) == (
            entry.name,
            entry.url,
            entry.commit,
        ), path
        # Written by the script, so a hand edit or a stray format shows as a difference.
        assert path.read_text(encoding="utf-8") == fc.render(record), path


def test_expected_records_hold_no_machine_paths() -> None:
    for path in (CORPUS.parent / "expected").glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"/home/|/Users/|/tmp/|[A-Z]:\\\\|hostedtoolcache", text), path


def test_each_python_entry_holds_its_dependencies_at_recorded_versions() -> None:
    entries = fc.load_corpus(CORPUS)
    python = {entry.name for entry in entries if entry.ecosystem == "python"}
    held = {path.stem for path in (CORPUS.parent / "constraints").glob("*.txt")}

    assert held == python
    for name in sorted(python):
        path = fc.constraints_path(CORPUS, name)
        text = path.read_text(encoding="utf-8")
        assert text.startswith(fc.CONSTRAINTS_HEADER), path
        pins = [line for line in text.splitlines() if line and not line.startswith("#")]
        assert pins == sorted(pins) and pins, path
        # A path or URL install would not resolve on another machine; the project itself is
        # the clone, installed editable, never a constraint.
        for line in pins:
            assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*==[^\s@;]+", line), (path, line)
        assert not any(line.split("==")[0].lower() == name for line in pins), path


def test_utfcpp_selection_and_seeded_toolchain() -> None:
    [entry] = [entry for entry in fc.load_corpus(CORPUS) if entry.name == "utfcpp"]
    assert entry.ecosystem == "cpp" and entry.full_history
    assert [cmd.split()[:2] for cmd in entry.install] == [
        ["cmake", "-S"],
        ["cmake", "--build"],
        ["cmake", "--install"],
    ]
    record = json.loads(fc.expected_path(CORPUS, entry.name).read_text(encoding="utf-8"))
    [step] = [s for s in record["gate_fast"]["steps"] if s["id"] == "tests:cpp"]
    # Two invocations each exercise all six CTest cases.
    assert step["status"] == "passed" and step["ctest_tests_executed"] == 12
    for profile in ("attack", "attack_release"):
        [order] = [lane for lane in record[profile]["lanes"] if lane["lane"] == "flakiness"]
        assert order["status"] == "passed" and record[profile]["decision"] == "SHIP"
    steps = _workflow()["jobs"]["corpus"]["steps"]
    [setup] = [s for s in steps if "locks/cmake.txt" in s.get("run", "")]
    assert setup["if"] == "matrix.name == 'utfcpp'"
    assert "--require-hashes" in setup["run"] and "--only-binary=:all:" in setup["run"]
    assert steps.index(setup) < next(
        i for i, s in enumerate(steps) if "scripts/field_corpus.py --only" in s.get("run", "")
    )
    locked = (CORPUS.parents[2] / "locks/cmake.txt").read_text(encoding="utf-8")
    assert "\ncmake==4.1.3 " in locked
    # Include the verified Linux x86-64 wheel used in the first real CTest trial.
    assert (
        "--hash=sha256:81f11b72bc59cbe547d9f283487ef0519bf68176edffcdfa1a4dc5a52f292369" in locked
    )


def test_commons_cli_installation_and_review_are_in_the_weekly_plan() -> None:
    entries = fc.load_corpus(CORPUS)
    [cli] = [entry for entry in entries if entry.name == "commons-cli"]
    assert cli.ecosystem == "java" and cli.full_history
    assert cli.install == ("mvn -B -ntp -C clean install",)
    assert cli.hand_checked == "REVIEW" and not cli.gaps
    record = json.loads(fc.expected_path(CORPUS, cli.name).read_text(encoding="utf-8"))
    [step] = [s for s in record["gate_fast"]["steps"] if s["id"] == "tests:java"]
    assert step["status"] == "review" and step["maven_tests_executed"] == 916
    for block, _ in fc.VERDICT_BLOCKS:
        assert record[block]["decision"] == cli.hand_checked
    assert "| Java |" in fc.render_verdicts(CORPUS)


# The hand checks describe the original CI. Only the measured release differences are allowed.
_ADVISORY_BLOCKERS = {"attrs", "click", "commander", "httpx", "zek"}


def _reviewed_release(record: dict[str, Any]) -> dict[str, Any]:
    import copy

    result = copy.deepcopy(record["attack"])
    result["profile"] = "release"
    if record["name"] == "commons-cli":
        [deps] = [row for row in result["lanes"] if row["lane"] == "dependencies"]
        assert deps == {"lane": "dependencies", "status": "passed", "findings": []}
        deps.update(
            status="review",
            findings=[{"rule_id": "provenance.MANAGED_VERSION", "severity": "major"}],
        )
    if record["name"] in _ADVISORY_BLOCKERS or record["name"] == "typer":
        blocking = record["name"] in _ADVISORY_BLOCKERS
        result.update(decision="NO_SHIP" if blocking else "REVIEW", exit_code=2 if blocking else 1)
        [security] = [row for row in result["lanes"] if row["lane"] == "code_security"]
        assert security["status"] == "passed"
        security["status"] = "failed" if blocking else "review"
        security["findings"].append(
            {"rule_id": "security.SEC_DEP_VULN", "severity": "blocker" if blocking else "major"}
        )
        security["findings"].sort(key=lambda f: f["rule_id"])
    return result


def test_q8_measures_distinct_repositories_in_all_six_languages() -> None:
    entries = fc.load_corpus(CORPUS)
    upstreams = {row.url.lower().rstrip("/").removesuffix(".git") for row in entries}
    assert len(upstreams) == len(entries) >= 15
    assert {row.ecosystem for row in entries} >= {"python", "node", "rust", "go", "java", "cpp"}
    for row in entries:
        record = json.loads(fc.expected_path(CORPUS, row.name).read_text(encoding="utf-8"))
        for block, _ in fc.VERDICT_BLOCKS:
            if block == "attack_release":
                assert record[block] == _reviewed_release(record), row.name
            else:
                assert record[block]["decision"] == row.hand_checked, (row.name, block)
        if row.name in _ADVISORY_BLOCKERS or row.name == "typer":
            assert row.online_advisories
            if row.hand_checked != "NO_SHIP":
                assert "OSV" in row.gaps["attack_release"]


def test_zek_build_error_is_never_counted_as_a_failed_test() -> None:
    [entry] = [row for row in fc.load_corpus(CORPUS) if row.name == "zek"]
    record = json.loads(fc.expected_path(CORPUS, entry.name).read_text(encoding="utf-8"))
    assert entry.hand_checked == "NO_SHIP"
    for block in ("attack", "attack_release"):
        assert record[block]["exit_code"] == 2
        [lane] = [item for item in record[block]["lanes"] if item["lane"] == "flakiness"]
        assert lane["status"] == "failed"
        assert lane["findings"] == [
            {"rule_id": "flakiness.incomplete_run_failure", "severity": "blocker"}
        ]


def test_pflag_order_failure_stays_visible_in_both_profiles() -> None:
    [entry] = [row for row in fc.load_corpus(CORPUS) if row.name == "pflag"]
    record = json.loads(fc.expected_path(CORPUS, entry.name).read_text(encoding="utf-8"))
    assert entry.hand_checked == "REVIEW"
    for block in ("attack", "attack_release"):
        assert record[block]["exit_code"] == 1
        [lane] = [item for item in record[block]["lanes"] if item["lane"] == "flakiness"]
        assert lane["status"] == "review"
        assert {"rule_id": "flakiness.flaky_test", "severity": "major"} in lane["findings"]


def test_the_corpus_starts_with_the_hand_field_tested_repositories() -> None:
    urls = {entry.url for entry in fc.load_corpus(CORPUS)}

    assert {
        "https://github.com/pallets/click",
        "https://github.com/python-attrs/attrs",
        "https://github.com/encode/httpx",
        "https://github.com/psf/requests",
        "https://github.com/fastapi/typer",
        "https://github.com/tj/commander.js",
        "https://github.com/dtolnay/semver",
        "https://github.com/google/uuid",
    } <= urls


_HAND = 'hand_checked = "SHIP"\n'
_WHY = 'hand_checked_why = "its own CI passed at this commit"\n'
_GOOD = (
    'name = "x"\nurl = "https://example.invalid/x"\ncommit = "' + "a" * 40 + '"\n' + _HAND + _WHY
)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_GOOD.replace("a" * 40, "abc123") + 'ecosystem = "go"\n', "40-character"),
        (_GOOD + 'ecosystem = "cobol"\n', "ecosystem must be one of"),
        (_GOOD.replace("https://", "http://") + 'ecosystem = "go"\n', "https://"),
        (_GOOD.replace('"x"', '"X Y"', 1) + 'ecosystem = "go"\n', "name must match"),
        (_GOOD + 'ecosystem = "go"\nbranch = "main"\n', "unknown keys branch"),
        (_GOOD + 'ecosystem = "go"\ninstall = "npm ci"\n', "install must be a list"),
        (_GOOD + 'ecosystem = "python"\nversion_tag = "latest"\n', "version_tag"),
        (
            _GOOD + 'ecosystem = "python"\nversion_tag = { name="v1.0", object="abc" }\n',
            "version_tag",
        ),
        (
            _GOOD
            + 'ecosystem = "python"\nversion_tag = { name="../HEAD", object="'
            + "b" * 40
            + '" }\n',
            "version_tag",
        ),
        (_GOOD + 'ecosystem = "go"\nfull_history = "false"\n', "must be a boolean"),
        (_GOOD + 'ecosystem = "go"\nfull_history = 1\n', "must be a boolean"),
        # The verdict a careful engineer gives the commit: an entry without one is not a
        # corpus entry, and NOT_RUN is what sdetkit says, never what a person concludes.
        (_GOOD.replace(_HAND, "") + 'ecosystem = "go"\n', "hand_checked must be one of SHIP"),
        (_GOOD.replace('"SHIP"', '"NOT_RUN"') + 'ecosystem = "go"\n', "hand_checked must be one"),
        (_GOOD.replace(_WHY, "") + 'ecosystem = "go"\n', "hand_checked_why must be one line"),
        (
            _GOOD.replace(_WHY, 'hand_checked_why = "one\\ntwo"\n') + 'ecosystem = "go"\n',
            "hand_checked_why must be one line",
        ),
        (_GOOD + 'ecosystem = "go"\nattack_gap = ""\n', "attack_gap must be one line"),
        (_GOOD + 'ecosystem = "go"\nflakiness_gap = "x"\n', "unknown keys flakiness_gap"),
    ],
)
def test_a_bad_entry_is_refused(tmp_path: Path, body: str, message: str) -> None:
    corpus = tmp_path / "corpus.toml"
    corpus.write_text("[[repository]]\n" + body, encoding="utf-8")

    with pytest.raises(fc.CorpusError, match=message):
        fc.load_corpus(corpus)


def test_fetch_keeps_only_the_pinned_version_tag_and_its_history(tmp_path: Path) -> None:
    upstream = tmp_path / "upstream"
    upstream.mkdir()

    def git(repo: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=repo,
            text=True,
        ).strip()

    git(upstream, "init", "-q")
    git(upstream, "commit", "--allow-empty", "-qm", "release")
    git(upstream, "tag", "-a", "1.0.0", "-m", "first release")
    tag = git(upstream, "rev-parse", "refs/tags/1.0.0")
    git(upstream, "commit", "--allow-empty", "-qm", "development")
    pin = git(upstream, "rev-parse", "HEAD")
    git(upstream, "commit", "--allow-empty", "-qm", "later")
    git(upstream, "tag", "2.0.0")

    env = fc.corpus_env(fc.Entry("x", upstream.as_uri(), pin, "python"))
    dest = tmp_path / "clone"
    fc.fetch(fc.Entry("x", upstream.as_uri(), pin, "python"), dest, env)
    assert git(dest, "rev-parse", "--is-shallow-repository") == "true"
    assert git(dest, "tag") == ""

    corpus = tmp_path / "corpus.toml"
    corpus.write_text(
        "[[repository]]\n" + _GOOD.replace("a" * 40, pin) + 'ecosystem = "python"\n'
        f'version_tag = {{ name = "1.0.0", object = "{tag}" }}\n',
        encoding="utf-8",
    )
    entry = fc.load_corpus(corpus)[0]
    entry = replace(entry, url=upstream.as_uri())
    fc.fetch(entry, dest, env)
    assert git(dest, "rev-parse", "HEAD") == pin
    assert git(dest, "rev-parse", "--is-shallow-repository") == "false"
    assert git(dest, "tag") == "1.0.0"
    assert git(dest, "describe", "--tags", "--long").startswith("1.0.0-1-g")
    assert git(dest, "status", "--porcelain") == ""

    # Release needs all ancestors but no unrelated tags or newer branches.
    corpus.write_text(
        "[[repository]]\n"
        + _GOOD.replace("a" * 40, pin)
        + 'ecosystem = "python"\nfull_history = true\n',
        encoding="utf-8",
    )
    full = replace(fc.load_corpus(corpus)[0], url=upstream.as_uri())
    fc.fetch(full, dest, env)
    assert git(dest, "rev-parse", "HEAD") == pin
    assert git(dest, "rev-parse", "--is-shallow-repository") == "false"
    assert git(dest, "rev-list", "--count", "--all") == "2"
    assert git(dest, "tag") == ""

    git(upstream, "tag", "-f", "1.0.0")
    with pytest.raises(fc.CorpusError, match="tag object"):
        fc.fetch(entry, dest, env)
    later = git(upstream, "rev-parse", "HEAD")
    unrelated = replace(entry, version_tag=replace(entry.version_tag, object=later))
    with pytest.raises(fc.CorpusError, match="ancestor"):
        fc.fetch(unrelated, dest, env)


def test_an_entry_holds_its_hand_checked_verdict_and_its_gaps(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.toml"
    gaps = "".join(f'{key}_gap = "why {key} differs"\n' for key in ("gate_fast", "attack_release"))
    corpus.write_text("[[repository]]\n" + _GOOD + 'ecosystem = "go"\n' + gaps, encoding="utf-8")

    [entry] = fc.load_corpus(corpus)

    assert entry.hand_checked == "SHIP"
    assert entry.hand_checked_why == "its own CI passed at this commit"
    assert entry.gaps == {
        "gate_fast": "why gate_fast differs",
        "attack_release": "why attack_release differs",
    }


def test_duplicate_names_are_refused(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.toml"
    entry = "[[repository]]\n" + _GOOD + 'ecosystem = "go"\n'
    corpus.write_text(entry + entry, encoding="utf-8")

    with pytest.raises(fc.CorpusError, match="duplicate names x"):
        fc.load_corpus(corpus)


def test_python_placeholder_is_only_for_python_entries(tmp_path: Path) -> None:
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "node", ("{python} -V",))

    with pytest.raises(fc.CorpusError, match="only defined for python entries"):
        fc.install(entry, tmp_path, {}, sys.executable, [])


# --- reducing the reports ---------------------------------------------------------------------


def _gate_payload() -> dict[str, Any]:
    return {
        "failed_steps": ["mypy", "pytest"],
        "skipped_steps": [
            {"id": "ci_templates", "reason": "not enabled"},
            {"id": "tests:go", "reason": "go is not installed (/work/repo has a go.mod)"},
        ],
        "steps": [
            {"id": "ruff", "ok": True, "rc": 0, "cmd": ["python", "-m", "ruff", "check", "."]},
            {"id": "mypy", "ok": False, "rc": 1, "cmd": ["python", "-m", "mypy"]},
            {
                "id": "pytest",
                "ok": False,
                "rc": 1,
                "cmd": ["python", "-m", "pytest", "-q"],
                "environment_problem": "pytest is not installed in /work/repo/.venv",
            },
            {
                "id": "tests:javascript_typescript:web",
                "ok": True,
                "cmd": ["npm", "test"],
                "working_directory": "web",
            },
        ],
        "verdict": {"decision": "NO_SHIP", "reasons": ["step failed: mypy"]},
    }


def test_a_gate_step_needing_review_is_never_counted_as_a_pass() -> None:
    step = {"id": "tests:go", "ok": True, "rc": 1, "review": "failed only in another order"}
    record = fc.reduce_gate_fast({"steps": [step]}, 0, _plain)
    assert record["steps"] == [{"id": "tests:go", "status": "review"}]


@pytest.mark.parametrize(
    ("suite", "command", "key", "total"),
    [
        ("tests:java", ["mvn", "test"], "maven_tests_executed", 916),
        ("tests:cpp:lib", ["ctest", "--test-dir", "build"], "ctest_tests_executed", 12),
    ],
)
def test_gate_records_executions_even_when_the_verdict_stays_the_same(
    suite: str, command: list[str], key: str, total: int
) -> None:
    step = {"id": suite, "cmd": command, "ok": True, "rc": 0}
    if suite == "tests:java":
        step["review"] = "Some tests were skipped"
    before = fc.reduce_gate_fast({"steps": [{**step, key: total}]}, 0, _plain)
    after = fc.reduce_gate_fast({"steps": [{**step, key: 1}]}, 0, _plain)
    assert before["steps"][0][key] == total
    assert before["steps"][0]["status"] == after["steps"][0]["status"]
    assert fc.diff(fc.render(before), fc.render(after), "sample")


@pytest.mark.parametrize("value", [None, True, 0, -1, 1.0, "1"])
@pytest.mark.parametrize(
    ("suite", "command", "key"),
    [
        ("tests:java:core", ["./mvnw", "test"], "maven_tests_executed"),
        ("tests:cpp", ["CTest.exe"], "ctest_tests_executed"),
    ],
)
def test_empty_or_malformed_suite_counts_are_not_reviewable(
    suite: str, command: list[str], key: str, value: object
) -> None:
    step: dict[str, Any] = {"id": suite, "cmd": command, "ok": True, "rc": 0}
    if value is not None:
        step[key] = value
    with pytest.raises(fc.CorpusError, match=key):
        fc.reduce_gate_fast({"steps": [step]}, 0, _plain)


@pytest.mark.parametrize("chain", [None, "ctest", [{}], [{"cmd": [None]}], [{"cmd": [""]}]])
def test_gate_refuses_a_malformed_ctest_command_chain(chain: object) -> None:
    step = {
        "id": "tests:cpp",
        "ok": True,
        "cmd": ["ctest"],
        "chain": chain,
        "ctest_tests_executed": 12,
    }
    with pytest.raises(fc.CorpusError, match="command"):
        fc.reduce_gate_fast({"steps": [step]}, 0, _plain)


def test_gate_checks_maven_before_gradle_without_requiring_counts_for_gradle() -> None:
    gradle = {"id": "tests:java", "cmd": ["./gradlew", "test"], "ok": True, "rc": 0}
    chain = [{"cmd": ["mvn", "test"], "rc": 0}, {"cmd": gradle["cmd"], "rc": 0}]
    mixed = {**gradle, "chain": chain, "review": "Some tests were skipped"}
    with pytest.raises(fc.CorpusError, match="maven_tests_executed"):
        fc.reduce_gate_fast({"steps": [mixed]}, 0, _plain)

    failed = {"id": "tests:cpp", "cmd": ["ctest"], "ok": False, "rc": 8}
    missing = {**failed, "environment_problem": "CTest missing"}
    record = fc.reduce_gate_fast({"steps": [gradle, failed, missing]}, 2, _plain)
    assert [s["status"] for s in record["steps"]] == ["passed", "failed", "not_run"]


def test_gate_fast_reduces_to_decision_steps_and_skips() -> None:
    normalize = fc.normalizer({"repo": ["/work/repo"]})

    record = fc.reduce_gate_fast(_gate_payload(), 2, normalize)

    assert record == {
        "exit_code": 2,
        "decision": "NO_SHIP",
        "steps": [
            {"id": "ruff", "status": "passed", "cmd": "python -m ruff check ."},
            {"id": "mypy", "status": "failed", "cmd": "python -m mypy"},
            {"id": "pytest", "status": "not_run", "cmd": "python -m pytest -q"},
            {
                "id": "tests:javascript_typescript:web",
                "status": "passed",
                "cmd": "npm test",
                "working_directory": "web",
            },
        ],
        "failed_steps": ["mypy", "pytest"],
        "skipped_steps": [
            {"id": "ci_templates", "reason": "not enabled"},
            {"id": "tests:go", "reason": "go is not installed (<repo> has a go.mod)"},
        ],
        # Reasons are kept only when the verdict is NOT_RUN: a NO_SHIP's are its failed steps.
        "not_run_reasons": [],
    }


def test_gate_fast_keeps_the_not_run_reasons() -> None:
    payload = {
        "steps": [],
        "verdict": {"decision": "NOT_RUN", "reasons": ["tests:go did not run: no go"]},
    }

    record = fc.reduce_gate_fast(payload, 2, _plain)

    assert record["decision"] == "NOT_RUN"
    assert record["not_run_reasons"] == ["tests:go did not run: no go"]


def test_a_missing_report_is_its_own_decision() -> None:
    assert fc.reduce_gate_fast(None, 1, _plain) == {"exit_code": 1, "decision": "NO_REPORT"}
    assert fc.reduce_doctor(None, None, _plain) == {"exit_code": None, "decision": "NO_REPORT"}


def _finding(tool: str, kind: str, file: str) -> dict[str, Any]:
    return {"tool": tool, "kind": kind, "location": {"file": file, "line": 3, "column": 1}}


def _doctor_payload() -> dict[str, Any]:
    return {
        "tool_runs": [
            {
                "tool": "ruff",
                "status": "failed",
                "applies": True,
                "command": ["/work/repo/.venv/bin/python", "-m", "ruff", "check", "."],
                "summary": "2 findings",
                "duration_ms": 120,
            },
            {
                "tool": "mypy",
                "status": "passed",
                "applies": True,
                "command": ["/work/repo/.venv/bin/python", "-m", "mypy", "src"],
                "more_commands": [["/work/repo/.venv/bin/python", "-m", "mypy", "tests"]],
            },
            {
                "tool": "pytest",
                "status": "not_run",
                "applies": True,
                "command": [],
                "reason": "pytest is not installed in /work/repo/.venv/bin/python",
            },
            {
                "tool": "tests:go",
                "status": "not_run",
                "applies": False,
                "command": [],
                "reason": "no Go detected",
                "working_directory": "svc",
            },
        ],
        "findings": [
            _finding("ruff", "lint", "src/b.py"),
            _finding("ruff", "lint", "src/a.py"),
            _finding("ruff", "lint", "src/a.py"),
            _finding("pytest", "tool_error", ""),
        ],
        "failed_checks": ["pyproject", "deps"],
        "verdict": {"decision": "NOT_RUN", "reasons": ["pytest could not run"]},
    }


def test_doctor_reduces_to_tools_checks_and_findings_by_file() -> None:
    normalize = fc.normalizer({"repo": ["/work/repo"]})

    record = fc.reduce_doctor(_doctor_payload(), 2, normalize)

    assert record == {
        "exit_code": 2,
        "decision": "NOT_RUN",
        "tool_runs": [
            {
                "tool": "ruff",
                "status": "failed",
                "applies": True,
                "cmd": "<repo>/.venv/bin/python -m ruff check .",
            },
            {
                "tool": "mypy",
                "status": "passed",
                "applies": True,
                "cmd": [
                    "<repo>/.venv/bin/python -m mypy src",
                    "<repo>/.venv/bin/python -m mypy tests",
                ],
            },
            {
                "tool": "pytest",
                "status": "not_run",
                "applies": True,
                "reason": "pytest is not installed in <repo>/.venv/bin/python",
            },
            {
                "tool": "tests:go",
                "status": "not_run",
                "applies": False,
                "working_directory": "svc",
                "reason": "no Go detected",
            },
        ],
        "failed_checks": ["deps", "pyproject"],
        "not_run_reasons": ["pytest could not run"],
        "findings": [
            {"tool": "pytest", "kind": "tool_error", "file": "", "count": 1},
            {"tool": "ruff", "kind": "lint", "file": "src/a.py", "count": 2},
            {"tool": "ruff", "kind": "lint", "file": "src/b.py", "count": 1},
        ],
    }


def _attack_finding(rule: str, severity: str, **location: Any) -> dict[str, Any]:
    return {
        "schema_version": "sdetkit.finding.v1",
        "rule_id": rule,
        "severity": severity,
        "location": location,
        "message": f"3 findings of {rule} in /work/repo",
        "evidence": "/work/repo/src/a.py:3",
        "fix": "fix it",
        "verify": "python -m sdetkit attack",
    }


def _attack_lane(lane: str, status: str, **more: Any) -> dict[str, Any]:
    return {
        "schema_version": "sdetkit.lane.v1",
        "lane": lane,
        "status": status,
        "not_run_reason": None,
        "setup_command": None,
        "tool_runs": [
            {
                "command": ["/work/repo/.venv/bin/python"],
                "cwd": "/work/repo",
                "interpreter": "python",
                "duration": 12.345,
                "rc": 0,
                "stdout": "stdout.log",
                "stderr": "stderr.log",
            }
        ],
        "findings": [],
        "evidence_dir": f"/home/me/.cache/sdetkit/projects/repo-0a1b2c/lanes/{lane}",
        "engine": {
            "name": "sdetkit",
            "version": "2.0.0",
            "installed": True,
            "install_command": "pip install sdetkit",
        },
        **more,
    }


def _attack_payload(profile: str = "default") -> dict[str, Any]:
    return {
        "schema_version": "sdetkit.verdict.v1",
        "source": "attack",
        "decision": "NO_SHIP",
        "reasons": ["lane:project_checks: NOT_RUN", "lane:code_security: NO_SHIP"],
        "next_action": "python -m pip install ruff",
        "profile": profile,
        "root": "/work/repo",
        "lanes": [
            _attack_lane(
                "project_checks",
                "not_run",
                not_run_reason="sdetkit gate fast read NOT_RUN: ruff is not installed in "
                "/work/repo/.venv/bin/python",
                setup_command="python -m pip install ruff",
            ),
            _attack_lane(
                "code_security",
                "failed",
                findings=[
                    _attack_finding("security.SEC_EVAL", "major", file="src/b.py", line=9),
                    _attack_finding("security.SEC_DEBUG_PRINT", "minor", file="src/a.py", line=3),
                    _attack_finding("security.SEC_SECRET_PATTERN", "blocker", file="k.pem", line=1),
                    _attack_finding("security.SEC_EVAL", "blocker", file="src/a.py", line=7),
                    _attack_finding("security.SEC_EVAL", "major", file="src/c.py", line=2),
                ],
            ),
            _attack_lane("repo_health", "passed"),
        ],
        "not_tested": [{"lane": "project_checks", "reason": "...", "setup_command": "..."}],
        "not_applicable": ["test_strength", "test_integrity"],
        "skipped": [],
        "surviving_mutants": [],
    }


def test_attack_reduces_to_decision_lanes_and_rule_ids() -> None:
    normalize = fc.normalizer({"repo": ["/work/repo"], "home": ["/home/me"]})

    record = fc.reduce_attack(_attack_payload("release"), 2, normalize)

    assert record == {
        "exit_code": 2,
        "decision": "NO_SHIP",
        "profile": "release",
        "lanes": [
            {
                "lane": "project_checks",
                "status": "not_run",
                "not_run_reason": "sdetkit gate fast read NOT_RUN: ruff is not installed in "
                "<repo>/.venv/bin/python",
                "findings": [],
            },
            {
                "lane": "code_security",
                "status": "failed",
                # One line per rule, at the worst severity any of its findings has, sorted by
                # rule id: how many there are and what they say changes without the verdict.
                "findings": [
                    {"rule_id": "security.SEC_DEBUG_PRINT", "severity": "minor"},
                    {"rule_id": "security.SEC_EVAL", "severity": "blocker"},
                    {"rule_id": "security.SEC_SECRET_PATTERN", "severity": "blocker"},
                ],
            },
            {"lane": "repo_health", "status": "passed", "findings": []},
        ],
        "not_applicable": ["test_strength", "test_integrity"],
    }
    # Nothing of the machine or the run is left: no path, no duration, no evidence folder.
    assert not re.search(r"/work/|/home/|12\.345|0a1b2c", json.dumps(record))


def test_an_attack_that_wrote_no_report_is_its_own_decision() -> None:
    assert fc.reduce_attack(None, 2, _plain) == {"exit_code": 2, "decision": "NO_REPORT"}
    # A report without a decision is not a verdict either.
    assert fc.reduce_attack({"lanes": []}, 0, _plain)["decision"] == "NO_VERDICT"


def test_the_runner_runs_the_front_door_after_gate_fast_and_doctor() -> None:
    runs = dict(fc.SDETKIT_RUNS)

    assert list(runs) == ["gate-fast", "doctor", "attack", "attack-release"]
    assert runs["attack"] == ("attack", "--format", "json")
    assert runs["attack-release"] == ("attack", "--profile", "release", "--format", "json")


def test_the_longest_path_is_replaced_first() -> None:
    normalize = fc.normalizer({"home": ["/home/me"], "repo": ["/home/me/work/click"]})

    assert normalize("/home/me/work/click/.venv and /home/me/.cache") == (
        "<repo>/.venv and ~/.cache"
    )


def test_a_local_venv_and_the_workflows_interpreter_read_the_same() -> None:
    # Locally sdetkit runs in a venv; the workflow installs it into setup-python's interpreter,
    # the same one that makes the project's .venv. Doctor quotes sdetkit's interpreter when the
    # project's has no mypy.
    local = fc.normalizer(
        {
            "repo": ["/home/me/corpus/work/attrs"],
            "python": ["/home/me/uv/cpython-3.12.13/bin/python3.12"],
            "sdetkit_python": ["/home/me/corpus/sdetkit-venv/bin/python"],
            "home": ["/home/me"],
        }
    )
    ci = fc.normalizer(
        {
            "repo": ["/home/runner/work/_temp/field-corpus/attrs"],
            "python": ["/opt/hostedtoolcache/Python/3.12.13/x64/bin/python3.12"],
            "sdetkit_python": ["/opt/hostedtoolcache/Python/3.12.13/x64/bin/python"],
            "home": ["/home/runner"],
        }
    )
    quoted = "{sdetkit} -m mypy typing_tests --python-executable={repo}/.venv/bin/python"

    assert local(
        quoted.format(
            sdetkit="/home/me/corpus/sdetkit-venv/bin/python", repo="/home/me/corpus/work/attrs"
        )
    ) == ci(
        quoted.format(
            sdetkit="/opt/hostedtoolcache/Python/3.12.13/x64/bin/python",
            repo="/home/runner/work/_temp/field-corpus/attrs",
        )
    )
    assert ci("/opt/hostedtoolcache/Python/3.12.13/x64/bin/python3.12 -V") == "<python> -V"


def test_machine_paths_are_specific(tmp_path: Path) -> None:
    paths = fc.machine_paths(tmp_path / "x", sys.executable)

    assert set(paths) == {role for role, _token in fc.PATH_TOKENS}
    assert str(tmp_path / "x") in paths["repo"]
    assert sys.executable in paths["sdetkit_python"]
    # A prefix such as /usr would also rewrite /usr/local/go.
    assert all(len(Path(text).parts) > 2 for texts in paths.values() for text in texts)


def test_diff_is_empty_when_the_record_matches() -> None:
    text = fc.render({"a": 1})

    assert fc.diff(text, text, "x") == []
    changes = "".join(fc.diff(text, fc.render({"a": 2}), "x"))
    assert "--- expected/x.json" in changes
    assert '-  "a": 1' in changes and '+  "a": 2' in changes
    assert "--- /dev/null" in "".join(fc.diff(None, text, "x"))


# --- the command line, from raw reports -------------------------------------------------------


def _corpus_with_raw(
    tmp_path: Path, *, frozen: str = "pip==25.1\n", held: str | None = None
) -> tuple[Path, Path]:
    corpus = tmp_path / "corpus" / "corpus.toml"
    corpus.parent.mkdir()
    corpus.write_text("[[repository]]\n" + _GOOD + 'ecosystem = "python"\n', encoding="utf-8")
    [entry] = fc.load_corpus(corpus)
    out = tmp_path / "out"
    constraints = None
    if held is not None:
        constraints = fc.constraints_path(corpus, "x")
        constraints.parent.mkdir()
        constraints.write_text(held)
    reports = [_gate_payload(), _doctor_payload(), _attack_payload(), _attack_payload("release")]

    def command(argv: list[str], **kwargs: Any) -> Any:
        Path(argv[-1]).write_text(json.dumps(reports.pop(0)), encoding="utf-8")
        return fc.CommandResult(2, "", "", 1.0)

    # Exercise the real writer so replay tests include its provenance and file digests.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fc, "fetch", lambda entry, dest, env: dest.mkdir(parents=True))
        patch.setattr(fc, "install", lambda *args, **kwargs: frozen)
        patch.setattr(fc, "venv_python", lambda venv: venv / "bin" / "python")
        patch.setattr(fc, "run_command", command)
        patch.setattr(fc, "machine_versions", lambda env: {})
        patch.setattr(fc, "machine_paths", lambda *args: {"repo": ["/work/repo"]})
        fc.run_entry(
            entry,
            workdir=tmp_path / "work",
            out_dir=out,
            sdetkit_python="py",
            python="py",
            constraints=constraints,
        )
    # Exercise replay without optional timing information.
    manifest = out / "raw" / "x.run.json"
    run = json.loads(manifest.read_bytes())
    del run["seconds"]
    manifest.write_text(json.dumps(run), encoding="utf-8")
    return corpus, out


@pytest.mark.parametrize("change", ["commit", "url", "install", "env", "ecosystem", "full_history"])
def test_replay_rejects_a_different_source_or_installation(tmp_path: Path, change: str) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    [entry] = fc.load_corpus(corpus)
    values = {
        "commit": "b" * 40,
        "url": "https://example.invalid/other",
        "install": ("other",),
        "env": {"PYTEST_ADDOPTS": "-k small"},
        "ecosystem": "node",
        "full_history": True,
    }
    with pytest.raises(fc.CorpusError, match="source"):
        fc.reduce_entry(replace(entry, **{change: values[change]}), out)


@pytest.mark.parametrize("fault", ["pin", "legacy", "tamper", "missing", "constraints", "manifest"])
def test_bad_evidence_cannot_replace_reviewed_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path, frozen="example==1.0\n", held="reviewed\n")
    expected = fc.expected_path(corpus, "x")
    held = fc.constraints_path(corpus, "x")
    expected.parent.mkdir(parents=True)
    expected.write_bytes(b"reviewed\n")
    raw = out / "raw"
    if fault == "pin":
        corpus.write_text(corpus.read_text().replace("a" * 40, "b" * 40))
    elif fault == "legacy":
        run = json.loads((raw / "x.run.json").read_text())
        (raw / "x.run.json").write_text(json.dumps({"exit_codes": run["exit_codes"]}))
    elif fault == "tamper":
        (raw / "x.attack-release.json").write_bytes((raw / "x.attack.json").read_bytes())
    elif fault == "missing":
        (raw / "x.doctor.json").unlink()
    elif fault == "constraints":
        (out / "constraints" / "x.txt").write_text("example==2.0\n")
    else:
        (raw / "x.run.json").write_text("[]")
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw", "--update"]
    assert fc.main(args) == 2
    error = capsys.readouterr().err.lower()
    assert "rerun" in error
    if fault == "tamper":
        assert "attack-release report" in error
    if fault == "missing":
        assert "doctor report" in error
    assert expected.read_bytes() == held.read_bytes() == b"reviewed\n"
    assert not (out / "records" / "x.json").exists()


def test_move_raw_artifacts_and_revise_human_notes_without_invalidating_run(tmp_path: Path) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    [entry] = fc.load_corpus(corpus)
    record = fc.reduce_entry(entry, out)
    moved = out.rename(tmp_path / "downloaded")
    assert fc.reduce_entry(replace(entry, hand_checked_why="verified again"), moved) == record
    run = json.loads((moved / "raw" / "x.run.json").read_bytes())
    assert run["source"]["commit"] == entry.commit
    for label, _ in fc.SDETKIT_RUNS:
        data = (moved / "raw" / f"x.{label}.json").read_bytes()
        assert run["report_sha256"][label] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("current", ["different==3.0\n", None])
def test_replay_cannot_overwrite_changed_or_removed_install_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current: str | None
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path, frozen="package==1.0\n", held="package>=1\n")
    lock = fc.constraints_path(corpus, "x")
    if current is None:
        lock.unlink()
    else:
        lock.write_text(current)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw", "--update"]
    assert fc.main(args) == 2
    assert (lock.read_text() if lock.exists() else None) == current
    assert not fc.expected_path(corpus, "x").exists()


@pytest.mark.parametrize("extra", [[], ["--unpinned"]])
def test_an_unpinned_replay_cannot_replace_newer_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path, frozen="package==1.0\n")
    lock = fc.constraints_path(corpus, "x")
    lock.parent.mkdir()
    lock.write_text("package==2.0\n")
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--update", *extra]
    assert fc.main([*args, "--from-raw"]) == 2
    assert lock.read_text() == "package==2.0\n"
    assert not fc.expected_path(corpus, "x").exists()


@pytest.mark.parametrize("unpinned", [False, True])
def test_live_output_cannot_replace_reviewed_constraints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unpinned: bool,
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, _ = _corpus_with_raw(tmp_path, held="keep==1\n")
    attempts = []

    def stop(*args: Any) -> None:
        attempts.append("fetch")
        raise fc.CorpusError("fixture fetch failure")

    monkeypatch.setattr(fc, "fetch", stop)
    args = [
        "--corpus",
        str(corpus),
        "--out-dir",
        str(corpus.parent),
        "--workdir",
        str(tmp_path / "clones"),
    ]
    assert fc.main([*args, *(["--unpinned"] if unpinned else [])]) == 2
    assert fc.constraints_path(corpus, "x").read_text() == "keep==1\n"
    assert not attempts
    assert "--out-dir" in capsys.readouterr().err


def test_a_linked_output_must_not_overwrite_the_reference_before_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path)
    reference = fc.expected_path(corpus, "x")
    reference.parent.mkdir()
    reference.write_bytes(b"reviewed\n")
    (out / "records").mkdir()
    (out / "records" / "x.json").hardlink_to(reference)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"]
    assert fc.main(args) == 2
    assert reference.read_bytes() == b"reviewed\n"
    assert "--out-dir" in capsys.readouterr().err


def test_a_fresh_intentional_dependency_refresh_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path, frozen="package==2.0\n")
    lock = fc.constraints_path(corpus, "x")
    lock.parent.mkdir()
    lock.write_text("package==1.0\n")

    def fresh_run(entry: fc.Entry, **kwargs: Any) -> None:
        assert kwargs["constraints"] is None

    monkeypatch.setattr(fc, "run_entry", fresh_run)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--update", "--unpinned"]
    assert fc.main([*args, "--workdir", str(tmp_path / "scratch")]) == 0
    assert lock.read_text() == "package==2.0\n"
    assert fc.main([*args, "--from-raw"]) == 0


def test_a_python_receipt_needs_the_installed_versions(tmp_path: Path) -> None:
    corpus, out = _corpus_with_raw(tmp_path, frozen="")
    [entry] = fc.load_corpus(corpus)
    with pytest.raises(fc.CorpusError, match="constraints"):
        fc.reduce_entry(entry, out)


def test_replaying_a_pinned_install_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path, frozen="package==1.0\n", held="package>=1\n")
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw", "--update"]
    assert fc.main(args) == 0
    assert fc.constraints_path(corpus, "x").read_text() == "package==1.0\n"
    assert fc.main(args) == 0


@pytest.mark.parametrize(
    "report",
    [{}, {"decision": "SHIP", "profile": "release"}, {"decision": "NO_SHIP", "profile": "default"}],
)
def test_an_invalid_result_cannot_be_promoted_even_if_its_digest_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, report: dict[str, str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path)
    raw = out / "raw"
    data = json.dumps(report).encode()
    (raw / "x.attack-release.json").write_bytes(data)
    manifest = raw / "x.run.json"
    run = json.loads(manifest.read_bytes())
    run["report_sha256"]["attack-release"] = hashlib.sha256(data).hexdigest()
    manifest.write_text(json.dumps(run))
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw", "--update"]
    assert fc.main(args) == 2
    assert not fc.expected_path(corpus, "x").exists()


@pytest.mark.parametrize("key,value", [("rc", None), ("command", []), ("rc", False)])
def test_ship_needs_a_completed_tool_command(key: str, value: object) -> None:
    lane = _attack_lane("install", "passed")
    lane["tool_runs"][0][key] = value
    assert not fc._supports_ship("attack", {"lanes": [lane]})


@pytest.mark.parametrize(
    "label,details,valid",
    [
        ("attack", {"lanes": []}, False),
        ("attack-release", {"lanes": [{"lane": "project_checks", "status": "failed"}]}, False),
        ("attack", {"lanes": [{"lane": "install", "status": "not_run"}]}, False),
        ("attack", {"lanes": [_attack_lane("install", "passed")]}, True),
        ("attack", {"lanes": [_attack_lane("install", "passed", tool_runs=[])]}, False),
        ("attack-release", {"lanes": [_attack_lane("install", "passed", tool_runs=[{}])]}, False),
        (
            "attack",
            {
                "lanes": [
                    _attack_lane(
                        "install",
                        "passed",
                        not_run_reason="missing runtime",
                        setup_command="install",
                    )
                ]
            },
            False,
        ),
        ("attack", {"lanes": [_attack_lane("install", "passed")], "skipped": ["flakiness"]}, False),
        (
            "attack",
            {"lanes": [_attack_lane("install", "passed"), _attack_lane("install", "passed")]},
            False,
        ),
        (
            "gate-fast",
            {"profile": "release", "steps": [{"id": "pytest", "ok": True, "rc": 0}]},
            False,
        ),
        (
            "gate-fast",
            {"gate_profile": "relaxed", "steps": [{"id": "pytest", "ok": True, "rc": 0}]},
            False,
        ),
        ("gate-fast", {"profile": None, "steps": [{"id": "pytest", "ok": True, "rc": 0}]}, False),
        ("gate-fast", {"steps": [{"id": "pytest", "ok": True, "rc": False}]}, False),
        ("gate-fast", {"steps": []}, False),
        ("gate-fast", {"steps": [{"id": "pytest", "ok": True, "rc": 1}]}, False),
        ("gate-fast", {"steps": [{"id": "pytest", "ok": True, "rc": 0}]}, True),
        ("doctor", {"tool_runs": [{"tool": "pytest", "status": "failed"}]}, False),
        (
            "doctor",
            {"tool_runs": [{"tool": "pytest", "status": "not_run", "applies": False}]},
            False,
        ),
        (
            "doctor",
            {
                "tool_runs": [
                    {"tool": "pytest", "status": "passed"},
                    {"tool": "go", "applies": False, "status": "not_run"},
                ]
            },
            True,
        ),
    ],
)
def test_a_successful_exit_and_matching_digest_need_passing_checks_for_ship(
    tmp_path: Path, label: str, details: dict[str, Any], valid: bool
) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    [entry] = fc.load_corpus(corpus)
    raw = out / "raw"
    report: dict[str, Any] = {"decision": "SHIP"}
    if label.startswith("attack"):
        report["profile"] = "release" if label == "attack-release" else "default"
    else:
        report = {"ok": True, "verdict": report}
        if label == "gate-fast":
            report.update(profile="fast", gate_profile="strict")
    data = json.dumps({**report, **details}).encode()
    (raw / f"x.{label}.json").write_bytes(data)
    manifest = raw / "x.run.json"
    run = json.loads(manifest.read_bytes())
    run["exit_codes"][label] = 0
    run["report_sha256"][label] = hashlib.sha256(data).hexdigest()
    manifest.write_text(json.dumps(run))
    if valid:
        assert fc.reduce_entry(entry, out)[label.replace("-", "_")]["decision"] == "SHIP"
    else:
        with pytest.raises(fc.CorpusError, match="SHIP"):
            fc.reduce_entry(entry, out)


def test_an_older_download_cannot_pass_or_overwrite_its_original_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    corpus, out = _corpus_with_raw(tmp_path)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"]
    assert fc.main([*args, "--update"]) == 0
    prior = (out / "records" / "x.json").read_bytes()
    manifest = out / "raw" / "x.run.json"
    run = json.loads(manifest.read_bytes())
    manifest.write_text(json.dumps({"exit_codes": run["exit_codes"], "paths": run["paths"]}))
    assert fc.main(args) == 1
    assert "unverified" in (out / "summary.md").read_text().lower()
    assert (out / "records" / "x.json").read_bytes() == prior
    assert "--update" not in capsys.readouterr().err


def test_update_then_compare_from_raw_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    monkeypatch.setattr(fc, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"]

    assert fc.main([*args, "--update"]) == 0
    expected = corpus.parent / "expected" / "x.json"
    record = json.loads(expected.read_text(encoding="utf-8"))
    assert record["gate_fast"]["decision"] == "NO_SHIP"
    assert record["doctor"]["tool_runs"][2]["reason"] == (
        "pytest is not installed in <repo>/.venv/bin/python"
    )
    assert record["schema_version"] == "sdetkit.field_corpus.record.v2"
    assert (record["attack"]["decision"], record["attack"]["profile"]) == ("NO_SHIP", "default")
    assert record["attack_release"] == fc.reduce_attack(
        _attack_payload("release"), 2, fc.normalizer({"repo": ["/work/repo"]})
    )
    assert (out / "records" / "x.json").read_text(encoding="utf-8") == fc.render(record)

    assert fc.main(args) == 0
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert (
        "| x | SHIP | NO_SHIP (exit 2) | NOT_RUN (exit 2) | NO_SHIP (exit 2) | NO_SHIP (exit 2) "
        "| matches |" in summary
    )

    record["gate_fast"]["decision"] = "SHIP"
    expected.write_text(fc.render(record), encoding="utf-8")
    assert fc.main(args) == 1
    assert '+    "decision": "NO_SHIP"' in (out / "x.diff").read_text(encoding="utf-8")
    assert "**differs**" in (out / "summary.md").read_text(encoding="utf-8")


def test_update_records_the_installed_versions_beside_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    frozen = fc.CONSTRAINTS_HEADER + "certifi==2026.1.1\nidna==3.11\n"
    corpus, out = _corpus_with_raw(tmp_path, frozen=frozen)
    monkeypatch.setattr(fc, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    args = ["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"]

    assert fc.main([*args, "--update"]) == 0
    held = corpus.parent / "constraints" / "x.txt"
    assert held.read_text(encoding="utf-8") == frozen
    assert f"wrote {held}" in capsys.readouterr().out

    assert fc.main([*args, "--update"]) == 0
    assert "wrote" not in capsys.readouterr().out
    assert "| same |" in (out / "summary.md").read_text(encoding="utf-8")


def test_corpus_venv_is_not_a_project_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.change_verifier import working_tree_patch

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True)

    # As in httpx, the project's own ignore rules don't cover .venv.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    git("init", "-q")
    (tmp_path / ".gitignore").write_text("venv*/\n", encoding="utf-8")
    git("add", ".gitignore")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        if "venv" in argv:
            # Python 3.12 creates an environment without its own .gitignore.
            python = cwd / ".venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("interpreter\n", encoding="utf-8")
        return fc.CommandResult(0, "", "", 0.1)

    monkeypatch.setattr(fc, "run_command", fake_run)
    entry = fc.Entry("example", "https://example.invalid/example", "a" * 40, "python")
    fc.install(entry, tmp_path, {}, "python3", [])
    assert git("status", "--porcelain") == ""
    assert working_tree_patch(tmp_path) == ""

    # Neither tracked edits nor untracked files outside this environment disappear.
    (tmp_path / ".gitignore").write_text("venv*/\nbuild/\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("answer = 42\n", encoding="utf-8")
    nested = tmp_path / "sub" / ".venv" / "project.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("value = 1\n", encoding="utf-8")
    patch = working_tree_patch(tmp_path)
    assert "b/.gitignore" in patch and "+build/" in patch
    assert "b/app.py" in patch
    assert "b/sub/.venv/project.py" in patch
    assert "+++ b/.venv/" not in patch


def test_corpus_install_refuses_an_existing_project_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_command(*args: Any, **kwargs: Any) -> None:
        pytest.fail("the runner tried to install into a project-owned directory")

    monkeypatch.setattr(fc, "run_command", unexpected_command)
    entry = fc.Entry("example", "https://example.invalid/example", "a" * 40, "python")
    existing = tmp_path / ".venv"
    existing.mkdir()
    with pytest.raises(fc.CorpusError, match=r"\.venv"):
        fc.install(entry, tmp_path, {}, "python3", [])
    assert list(existing.iterdir()) == []


def test_install_holds_a_python_project_at_its_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        calls.append((list(argv), dict(env)))
        if "venv" in argv:
            (cwd / ".venv" / "bin").mkdir(parents=True)
            (cwd / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
        frozen = "idna==3.11\ncertifi==2026.1.1\n" if "freeze" in argv else ""
        return fc.CommandResult(0, frozen, "", 0.1)

    monkeypatch.setattr(fc, "run_command", fake_run)
    constraints = tmp_path / "held versions" / "x.txt"
    constraints.parent.mkdir()
    constraints.write_text("idna==3.11\n", encoding="utf-8")
    entry = fc.Entry(
        "x",
        "https://example.invalid/x",
        "a" * 40,
        "python",
        ("{python} -m pip install -e . --group dev",),
    )
    log: list[str] = []

    frozen = fc.install(entry, tmp_path, {"PATH": "/bin"}, "python3", log, constraints)

    assert frozen == fc.CONSTRAINTS_HEADER + "certifi==2026.1.1\nidna==3.11\n"
    venv, upgrade, project, freeze = calls
    assert venv[0][:3] == ["python3", "-m", "venv"] and "PIP_CONSTRAINT" not in venv[1]
    for argv, env in (upgrade, project):
        assert argv[1:4] == ["-m", "pip", "install"]
        # pip splits PIP_CONSTRAINT on whitespace: the space in the path must not reach it.
        assert env["PIP_CONSTRAINT"] == constraints.resolve().as_uri()
        assert " " not in env["PIP_CONSTRAINT"]
    assert project[0][-4:] == ["-e", ".", "--group", "dev"]
    assert freeze[0][1:] == ["-m", "pip", "freeze", "--all", "--exclude-editable"]

    calls.clear()
    unpinned = tmp_path / "unpinned"
    unpinned.mkdir()
    fc.install(entry, unpinned, {"PATH": "/bin"}, "python3", log)
    assert not any("PIP_CONSTRAINT" in env for _argv, env in calls)

    calls.clear()
    go = fc.Entry("g", "https://example.invalid/g", "a" * 40, "go")
    assert fc.install(go, tmp_path, {"PATH": "/bin"}, "python3", log, constraints) == ""
    assert calls == []


def test_a_run_without_the_attack_reports_makes_a_record_that_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An artifact of a run made before the corpus ran the front door.
    corpus, out = _corpus_with_raw(tmp_path)
    (out / "raw" / "x.attack.json").unlink()
    (out / "raw" / "x.attack-release.json").unlink()
    run = {"exit_codes": {"gate-fast": 2, "doctor": 2}, "paths": {"repo": ["/work/repo"]}}
    (out / "raw" / "x.run.json").write_text(json.dumps(run), encoding="utf-8")
    monkeypatch.setattr(fc, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    assert fc.main(["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"]) == 1

    record = json.loads((out / "records" / "x.json").read_text(encoding="utf-8"))
    assert record["attack"] == {"exit_code": None, "decision": "NO_REPORT"}
    assert record["attack_release"] == {"exit_code": None, "decision": "NO_REPORT"}
    [entry] = fc.load_corpus(corpus)
    assert "x: the record has no attack verdict (NO_REPORT)" in fc.verdict_problems(entry, record)


def test_python_corpus_tests_can_find_project_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pytest-mypy-plugins looks up "mypy" on PATH even when pytest uses the right Python.
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "python")
    bindir = tmp_path / "work" / entry.name / ".venv" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "python").touch()
    monkeypatch.setattr(fc, "fetch", lambda *args: None)
    monkeypatch.setattr(fc, "install", lambda *args: "")
    monkeypatch.setattr(fc, "machine_versions", lambda env: {})
    original = os.environ["PATH"]

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        assert env["PATH"] == str(bindir) + os.pathsep + original
        assert argv[0] == "sdetkit-python"
        return fc.CommandResult(0, "{}", "", 1.0)

    monkeypatch.setattr(fc, "run_command", fake_run)
    fc.run_entry(
        entry,
        workdir=tmp_path / "work",
        out_dir=tmp_path / "reports",
        sdetkit_python="sdetkit-python",
        python="py",
    )
    assert os.environ["PATH"] == original


def test_run_entry_keeps_every_report_its_exit_code_and_its_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []
    codes = {"gate": 0, "doctor": 0, "attack": 1}

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        calls.append(list(argv))
        out = Path(argv[argv.index("--out") + 1])
        profile = "release" if "release" in argv else "default"
        report = {"decision": "REVIEW", "profile": profile, "verdict": {"decision": "REVIEW"}}
        out.write_text(json.dumps(report), encoding="utf-8")
        return fc.CommandResult(codes[argv[3]], "", "", 7.4)

    monkeypatch.setattr(fc, "fetch", lambda entry, dest, env: dest.mkdir(parents=True))
    monkeypatch.setattr(fc, "install", lambda *args, **kwargs: "")
    monkeypatch.setattr(fc, "machine_versions", lambda env: {"node": ["v22.0.0"]})
    monkeypatch.setattr(fc, "run_command", fake_run)
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "go")
    out_dir = tmp_path / "out"

    fc.run_entry(
        entry, workdir=tmp_path / "work", out_dir=out_dir, sdetkit_python="py", python="py"
    )

    assert [argv[:4] for argv in calls] == [
        ["py", "-m", "sdetkit", "gate"],
        ["py", "-m", "sdetkit", "doctor"],
        ["py", "-m", "sdetkit", "attack"],
        ["py", "-m", "sdetkit", "attack"],
    ]
    raw = out_dir / "raw"
    assert calls[2][3:] == ["attack", "--format", "json", "--out", str(raw / "x.attack.json")]
    assert calls[3][3:-1] == ["attack", "--profile", "release", "--format", "json", "--out"]
    assert calls[3][-1] == str(raw / "x.attack-release.json")
    run = json.loads((raw / "x.run.json").read_text(encoding="utf-8"))
    assert run["exit_codes"] == {"gate-fast": 0, "doctor": 0, "attack": 1, "attack-release": 1}
    # How long each run took: beside the record, never in it.
    assert run["seconds"] == {"gate-fast": 7.4, "doctor": 7.4, "attack": 7.4, "attack-release": 7.4}
    assert run["timeouts"] == {}
    assert run["versions"] == {"node": ["v22.0.0"]}
    assert "[x]   exit 1 in 7s" in capsys.readouterr().out
    record = fc.reduce_entry(entry, out_dir)
    assert record["attack_release"] == {
        "exit_code": 1,
        "decision": "REVIEW",
        "profile": "release",
        "lanes": [],
        "not_applicable": [],
    }
    assert "seconds" not in json.dumps(record) and "7.4" not in json.dumps(record)


def test_a_command_past_its_budget_is_a_timeout_in_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    budgets: list[float] = []

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> Any:
        budgets.append(timeout)
        if argv[3:5] == ["attack", "--format"]:
            # Killed at its budget, before it wrote a report.
            return fc.CommandResult(None, "partial output", "", float(timeout), timed_out=True)
        lane = {"lane": "flakiness", "status": "not_run", "not_run_reason": "node is v22.0.0"}
        report = {
            "decision": "NOT_RUN",
            "profile": "fast" if argv[3] == "gate" else "release",
            "gate_profile": "strict",
            "lanes": [lane],
            "verdict": {"decision": "SHIP"},
            "ok": True,
            "steps": [{"id": "doctor", "ok": True, "rc": 0}],
            "tool_runs": [{"tool": "go", "status": "passed"}],
        }
        Path(argv[argv.index("--out") + 1]).write_text(json.dumps(report), encoding="utf-8")
        return fc.CommandResult(0, "", "", 1.0)

    monkeypatch.setattr(fc, "fetch", lambda entry, dest, env: dest.mkdir(parents=True))
    monkeypatch.setattr(fc, "install", lambda *args, **kwargs: "")
    monkeypatch.setattr(fc, "machine_versions", lambda env: {"node": ["v22.0.0"]})
    monkeypatch.setattr(fc, "run_command", fake_run)
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "go")
    out_dir = tmp_path / "out"

    fc.run_entry(
        entry, workdir=tmp_path / "work", out_dir=out_dir, sdetkit_python="py", python="py"
    )

    # attack runs within its budget and the time gate fast and doctor left (each took 1 s), and
    # the command after a timeout still runs, within its own budget.
    gate, doctor, attack, release = (fc.SDETKIT_BUDGETS[label] for label, _a in fc.SDETKIT_RUNS)
    stopped = attack + (gate - 1) + (doctor - 1)
    assert budgets == [gate, doctor + gate - 1, stopped, release]
    assert f"[x]   timed out: stopped at {stopped}s" in capsys.readouterr().out
    # The output a killed run printed is not its report.
    assert not (out_dir / "raw" / "x.attack.json").exists()
    run = json.loads((out_dir / "raw" / "x.run.json").read_text(encoding="utf-8"))
    assert run["timeouts"] == {"attack": stopped}
    record = fc.reduce_entry(entry, out_dir)
    # The record holds the command's own budget: when it was stopped depends on how long the
    # commands before it took, which a record leaves out.
    assert record["attack"] == {"exit_code": None, "decision": "TIMEOUT", "budget_seconds": attack}
    assert record["gate_fast"]["decision"] == "SHIP"
    assert record["attack_release"]["decision"] == "NOT_RUN"
    # The machine's Node version, kept beside the reports, reads as a token in the record.
    assert record["attack_release"]["lanes"] == [
        {
            "lane": "flakiness",
            "status": "not_run",
            "not_run_reason": "node is <node-version>",
            "findings": [],
        }
    ]


def test_a_command_that_finishes_early_hands_its_unused_time_to_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    took = {"gate": 100.0, "doctor": 50.0, "attack": 2000.0}
    budgets: list[float] = []

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> Any:
        budgets.append(timeout)
        report = {"decision": "SHIP", "profile": "default", "lanes": [], "verdict": {}}
        Path(argv[argv.index("--out") + 1]).write_text(json.dumps(report), encoding="utf-8")
        return fc.CommandResult(0, "", "", took[argv[3]])

    monkeypatch.setattr(fc, "fetch", lambda entry, dest, env: dest.mkdir(parents=True))
    monkeypatch.setattr(fc, "install", lambda *args, **kwargs: "")
    monkeypatch.setattr(fc, "machine_versions", lambda env: {})
    monkeypatch.setattr(fc, "run_command", fake_run)
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "go")

    fc.run_entry(
        entry, workdir=tmp_path / "work", out_dir=tmp_path / "out", sdetkit_python="py", python="py"
    )

    gate, doctor, attack, release = (fc.SDETKIT_BUDGETS[label] for label, _a in fc.SDETKIT_RUNS)
    # A slow runner then stops a long attack no sooner than the whole budget does: typer's
    # attack --profile release took 26 minutes on one runner and more than 40 on another.
    assert budgets == [
        gate,
        doctor + gate - 100,
        attack + doctor + gate - 150,
        release + attack + doctor + gate - 2150,
    ]
    # The four together never run longer than the sum of their budgets.
    assert 100 + 50 + 2000 + budgets[-1] == sum(fc.SDETKIT_BUDGETS.values())


def test_the_budgets_fit_in_the_corpus_job() -> None:
    minutes = _workflow()["jobs"]["corpus"]["timeout-minutes"]
    # The rest of the job: setting up the toolchains and sdetkit, the fetch and the install.
    reserve = 10 * 60

    assert set(fc.SDETKIT_BUDGETS) == {label for label, _args in fc.SDETKIT_RUNS}
    # So a slow command is a TIMEOUT in its record, never a job cancelled before the record.
    assert sum(fc.SDETKIT_BUDGETS.values()) + reserve <= minutes * 60


def test_the_summary_shows_how_long_each_command_ran_and_where_one_stopped() -> None:
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "go", hand_checked="SHIP")
    record = {
        "gate_fast": {"decision": "SHIP", "exit_code": 0},
        "doctor": {"decision": "SHIP", "exit_code": 0},
        "attack": {"decision": "TIMEOUT", "exit_code": None, "budget_seconds": 2400},
        "attack_release": {"decision": "REVIEW", "exit_code": 1},
    }
    # attack ran 1 s past its own budget: the time gate fast and doctor left was its too.
    seconds = {"gate-fast": 1787.8, "doctor": 5.8, "attack": 2401.2}

    row = fc._summary_row(entry, record, "matches", seconds)

    assert row == (
        "| x | SHIP | SHIP (exit 0, 1788 s) | SHIP (exit 0, 6 s) | TIMEOUT (stopped at 2401 s) "
        "| REVIEW (exit 1) | matches |"
    )
    # Without the run's times, the record's own budget.
    assert "| TIMEOUT (stopped at 2400 s) |" in fc._summary_row(entry, record, "matches")


def test_the_machine_s_node_version_reads_as_a_token() -> None:
    # The flakiness lane names this machine's Node, which moves with the runner image.
    normalize = fc.normalizer({"repo": ["/work/repo"]}, {"node": ["v22.23.5"]})

    assert normalize("node --test shuffles from Node 26.1; this machine has v22.23.5.") == (
        "node --test shuffles from Node 26.1; this machine has <node-version>."
    )
    assert fc.normalizer({}, {"node": [""]})("v22.23.5") == "v22.23.5"


def test_a_run_that_left_nothing_to_reduce_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    (out / "raw" / "x.run.json").unlink()
    monkeypatch.setattr(fc, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    code = fc.main(["--corpus", str(corpus), "--out-dir", str(out), "--from-raw"])

    assert code == 2


def test_list_json_and_unknown_names(capsys: pytest.CaptureFixture[str]) -> None:
    assert fc.main(["--list-json"]) == 0
    names = json.loads(capsys.readouterr().out)
    assert names == [entry.name for entry in fc.load_corpus(CORPUS)]

    assert fc.main(["--only", "no-such-repository"]) == 2
    assert "not in the corpus: no-such-repository" in capsys.readouterr().err


def test_clones_never_go_inside_this_repository(capsys: pytest.CaptureFixture[str]) -> None:
    assert fc.main(["--only", "click", "--workdir", str(ROOT / "build" / "corpus")]) == 2
    assert "--workdir must be outside this repository" in capsys.readouterr().err


def test_the_environment_drops_the_callers_interpreter() -> None:
    entry = fc.Entry("x", "https://example.invalid/x", "a" * 40, "go", env={"GOFLAGS": "-mod=mod"})

    env = fc.corpus_env(entry, {"PATH": "/bin", "VIRTUAL_ENV": "/v", "PYTHONPATH": "/p"})

    assert env["PATH"] == "/bin" and env["GOFLAGS"] == "-mod=mod" and env["CI"] == "true"
    assert "VIRTUAL_ENV" not in env and "PYTHONPATH" not in env


# --- the hand-checked verdicts, the gaps and the page ----------------------------------------


def _record(**decisions: str) -> dict[str, Any]:
    blocks = {"gate_fast": "SHIP", "doctor": "SHIP", "attack": "SHIP", "attack_release": "SHIP"}
    blocks.update(decisions)
    return {block: {"decision": decision, "exit_code": 0} for block, decision in blocks.items()}


def _hand_entry(hand_checked: str = "SHIP", **gaps: str) -> Any:
    return fc.Entry(
        "x",
        "https://github.com/example/x",
        "a" * 40,
        "go",
        hand_checked=hand_checked,
        hand_checked_why="its own CI passed at this commit",
        gaps={key.removesuffix("_gap"): why for key, why in gaps.items()},
    )


def test_a_record_whose_verdicts_are_the_hand_checked_one_has_no_problem() -> None:
    assert fc.verdict_problems(_hand_entry(), _record()) == []
    review = _record(gate_fast="REVIEW", doctor="REVIEW", attack="REVIEW", attack_release="REVIEW")
    assert fc.verdict_problems(_hand_entry("REVIEW"), review) == []


def test_a_record_without_an_attack_block_is_a_problem() -> None:
    record = _record()
    del record["attack"]
    record["attack_release"] = {"decision": "NO_VERDICT", "exit_code": 2}

    assert fc.verdict_problems(_hand_entry(), record) == [
        "x: the record has no attack verdict (no attack block)",
        "x: the record has no attack --profile release verdict (NO_VERDICT)",
    ]


def test_a_verdict_that_differs_from_the_hand_checked_one_needs_a_declared_gap() -> None:
    record = _record(attack="NO_SHIP", attack_release="NOT_RUN")

    assert fc.verdict_problems(_hand_entry(), record) == [
        "x: attack reads NO_SHIP and the hand-checked verdict is SHIP: fix sdetkit, or say "
        "why in attack_gap",
        "x: attack --profile release reads NOT_RUN and the hand-checked verdict is SHIP: fix "
        "sdetkit, or say why in attack_release_gap",
    ]
    declared = _hand_entry(attack_gap="a false NO_SHIP", attack_release_gap="flakiness not run")
    assert fc.verdict_problems(declared, record) == []


def test_a_timeout_is_a_verdict_that_differs_and_needs_its_gap() -> None:
    record = _record(attack_release="TIMEOUT")

    assert fc.verdict_problems(_hand_entry(), record) == [
        "x: attack --profile release reads TIMEOUT and the hand-checked verdict is SHIP: fix "
        "sdetkit, or say why in attack_release_gap"
    ]
    slow = _hand_entry(attack_release_gap="TIMEOUT: the flakiness lane runs past its budget")
    assert fc.verdict_problems(slow, record) == []


def test_a_gap_whose_verdict_now_matches_is_stale() -> None:
    entry = _hand_entry(gate_fast_gap="ruff is not in its dev requirements")

    assert fc.verdict_problems(entry, _record()) == [
        "x: gate_fast_gap is stale: gate fast now reads the hand-checked SHIP; remove the gap"
    ]


def test_every_corpus_verdict_is_the_hand_checked_one_or_a_declared_gap() -> None:
    problems = []
    for entry in fc.load_corpus(CORPUS):
        record = json.loads(fc.expected_path(CORPUS, entry.name).read_text(encoding="utf-8"))
        problems += fc.verdict_problems(entry, record)
        # Each attack ran with its own profile (a TIMEOUT left no report to say so).
        for block, profile in (("attack", "default"), ("attack_release", "release")):
            verdict = record.get(block) or {}
            if verdict.get("decision") in fc.DECISIONS:
                assert verdict.get("profile") == profile, (entry.name, block)

    assert problems == []


def _two_entry_corpus(tmp_path: Path) -> Path:
    corpus = tmp_path / "corpus.toml"
    second = _GOOD.replace('"x"', '"y"', 1).replace("/x", "/y").replace('"SHIP"', '"NO_SHIP"')
    corpus.write_text(
        "[[repository]]\n"
        + _GOOD.replace("https://example.invalid/x", "https://github.com/example/x")
        + 'ecosystem = "go"\nattack_release_gap = "flakiness cannot shuffle here"\n'
        + "[[repository]]\n"
        + second
        + 'ecosystem = "node"\ngate_fast_gap = "reads SHIP: the failing test is skipped"\n',
        encoding="utf-8",
    )
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "x.json").write_text(json.dumps(_record(attack_release="NOT_RUN")), "utf-8")
    y = _record(doctor="NO_SHIP", attack="NO_SHIP", attack_release="NO_SHIP")
    (expected / "y.json").write_text(json.dumps(y), encoding="utf-8")
    return corpus


def test_the_verdict_table_is_made_from_the_corpus_and_the_records(tmp_path: Path) -> None:
    block = fc.render_verdicts(_two_entry_corpus(tmp_path))

    assert block.splitlines()[:4] == [
        "| Repository | Ecosystem | Hand-checked | gate fast | doctor | attack "
        "| attack --profile release | attack matches |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        "| [example/x](https://github.com/example/x) | Go | `SHIP` | `SHIP` | `SHIP` | `SHIP` "
        "| `NOT_RUN` | default profile only |",
        "| [example.invalid/y](https://example.invalid/y) | Node | `NO_SHIP` | `SHIP` "
        "| `NO_SHIP` | `NO_SHIP` | `NO_SHIP` | yes |",
    ]
    assert (
        "`attack` gives the hand-checked verdict on 2 of 2 entries, and "
        "`attack --profile release` on 1 of 2." in block
    )
    assert (
        "- **x**, `attack --profile release` reads `NOT_RUN`, hand-checked `SHIP`. "
        "Flakiness cannot shuffle here" in block
    )
    assert (
        "- **y**, `gate fast` reads `SHIP`, hand-checked `NO_SHIP`. "
        "Reads SHIP: the failing test is skipped" in block
    )
    assert "- **x**: `SHIP`. its own CI passed at this commit" in block
    assert block.endswith("\n") and not block.endswith("\n\n")


def test_write_page_replaces_only_what_is_between_the_markers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = _two_entry_corpus(tmp_path)
    page = tmp_path / "page.md"
    page.write_text(
        f"# Title\n\nabove\n\n{fc.PAGE_START}\nstale\n{fc.PAGE_END}\n\nbelow\n", encoding="utf-8"
    )
    args = ["--corpus", str(corpus), "--page", str(page), "--write-page"]

    assert fc.main(args) == 0
    text = page.read_text(encoding="utf-8")
    assert text == (
        f"# Title\n\nabove\n\n{fc.PAGE_START}\n\n{fc.render_verdicts(corpus)}\n{fc.PAGE_END}"
        "\n\nbelow\n"
    )
    assert f"wrote {page}" in capsys.readouterr().out

    assert fc.main(args) == 0
    assert "wrote" not in capsys.readouterr().out

    page.write_text("# Title\n\nno markers\n", encoding="utf-8")
    assert fc.main(args) == 2
    assert "has no" in capsys.readouterr().err


def test_the_page_s_verdict_table_is_the_one_the_corpus_and_the_records_make() -> None:
    page = PAGE.read_text(encoding="utf-8")

    assert fc.with_verdicts(page, fc.render_verdicts(CORPUS)) == page, (
        "docs/field-corpus.md is out of date: run python scripts/field_corpus.py --write-page"
    )


def test_the_page_names_what_a_record_holds_for_the_front_door() -> None:
    page = PAGE.read_text(encoding="utf-8")

    for command in ("sdetkit attack --format json", "sdetkit attack --profile release --format"):
        assert command in page
    for key in ("hand_checked", "hand_checked_why", "attack_gap", "attack_release_gap"):
        assert f"`{key}`" in page, key
    assert fc.SCHEMA_VERSION in page


# --- the workflow -----------------------------------------------------------------------------


def _workflow() -> dict[Any, Any]:
    payload = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_maven_uses_the_declared_jdk_before_running_the_corpus() -> None:
    workflow = _workflow()
    [run] = [
        step["run"]
        for step in workflow["jobs"]["corpus"]["steps"]
        if "scripts/field_corpus.py --only" in step.get("run", "")
    ]
    setup = run.split("python scripts/field_corpus.py --only", 1)[0]
    assert 'if [ "$NAME" = commons-cli ]' in setup
    assert 'export JAVA_HOME="${JAVA_HOME_21_X64:?}"' in setup
    assert 'export PATH="$JAVA_HOME/bin:$PATH"' in setup
    assert "javac -version" in setup and "mvn --version" in setup
    assert "JDK 21" in CORPUS.read_text(encoding="utf-8")


def test_the_workflow_only_reads_and_runs_one_job_per_entry() -> None:
    workflow = _workflow()
    corpus_job = workflow["jobs"]["corpus"]

    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in corpus_job
    assert corpus_job["strategy"]["matrix"]["name"] == "${{ fromJSON(needs.plan.outputs.names) }}"
    assert corpus_job["strategy"]["fail-fast"] is False
    steps = corpus_job["steps"]
    uses = [step.get("uses", "").split("@")[0] for step in steps]
    for action in ("actions/setup-python", "actions/setup-node", "actions/setup-go"):
        assert action in uses
    assert any("rustup default" in step.get("run", "") for step in steps)
    for step in steps:
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "build/field-corpus/"


_CORPUS_WHEEL_FLAGS = "--require-hashes --no-deps --force-reinstall --no-index"


def test_every_corpus_job_installs_the_one_wheel_from_the_plan() -> None:
    jobs = _workflow()["jobs"]
    plan = jobs["plan"]
    steps = jobs["corpus"]["steps"]
    builds = [s for s in plan["steps"] if "pip wheel" in s.get("run", "")]
    assert len(builds) == 1, "the plan must build one wheel for every corpus job"
    [build] = builds
    assert "pip wheel --no-build-isolation --no-index --no-deps" in build["run"]
    assert "python -I scripts/check_corpus_install.py build" in build["run"]
    upload = next(s for s in plan["steps"] if "actions/upload-artifact@" in s.get("uses", ""))
    download = next(s for s in steps if "actions/download-artifact@" in s.get("uses", ""))
    assert upload["with"]["name"] == plan["outputs"]["wheel_artifact"]
    assert upload["with"]["if-no-files-found"] == "error"
    assert download["with"]["name"] == "${{ needs.plan.outputs.wheel_artifact }}"
    assert download["with"]["path"] == "${{ runner.temp }}/corpus-wheel"
    install = next(s for s in steps if "pip check" in s.get("run", ""))
    assert steps.index(download) < steps.index(install)
    for key in ("source_sha", "wheel_sha256"):
        assert plan["outputs"][key] == "${{ steps.build.outputs." + key + " }}"
        assert install["env"][key.upper()] == "${{ needs.plan.outputs." + key + " }}"
    locked = "python -m pip install --require-hashes -r locks/runtime.txt"
    assert build["run"].index(locked) < build["run"].index("pip wheel")
    run = install["run"]
    requirements = '"$RUNNER_TEMP/corpus-requirements.txt"'
    before = run.index(
        'python -I scripts/check_corpus_install.py verify "$RUNNER_TEMP/corpus-wheel" '
        f"--requirements {requirements}"
    )
    pinned = f"python -m pip install {_CORPUS_WHEEL_FLAGS} -r {requirements}"
    assert [line for line in run.splitlines() if "pip install" in line] == [locked, pinned]
    wheel = run.index(pinned)
    after = run.index("python -I scripts/check_corpus_install.py installed")
    assert before < wheel < run.index("pip check") < after
    assert run.index(locked) < wheel
    assert all(" -e ." not in s.get("run", "") for s in steps)


@pytest.fixture
def corpus_wheel(tmp_path: Path) -> Path:
    version = "2.1.0"
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "sdetkit"\nversion = "{version}"\n', encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        ],
        cwd=tmp_path,
        check=True,
    )
    directory = tmp_path / "wheel files #1"
    directory.mkdir()
    return directory / f"sdetkit-{version}-py3-none-any.whl"


def test_corpus_wheel_guard_checks_source_version_digest_and_count(
    tmp_path: Path, corpus_wheel: Path
) -> None:
    script = ROOT / "scripts" / "check_corpus_install.py"
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    wheel = corpus_wheel
    directory = wheel.parent
    wheel.write_bytes(b"synthetic wheel")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()

    def check(
        stage: str = "verify", *args: str, **changes: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(script), stage, str(directory), *args],
            env={**os.environ, "SOURCE_SHA": sha, "WHEEL_SHA256": digest, **changes},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    built = check("build")
    assert built.returncode == 0, built.stderr
    assert set(built.stdout.splitlines()) == {f"source_sha={sha}", f"wheel_sha256={digest}"}
    assert check().returncode == 0
    assert check(SOURCE_SHA="0" * 40).returncode != 0
    assert check(WHEEL_SHA256="").returncode != 0
    requirements = tmp_path / "requirements.txt"
    output = ("--requirements", str(requirements))
    assert check("build", *output).returncode != 0
    assert check("verify", *output, SOURCE_SHA="0" * 40).returncode != 0
    assert check("verify", *output, WHEEL_SHA256="").returncode != 0
    assert not requirements.exists()
    requirements.write_text("previous evidence", encoding="utf-8")
    assert check("verify", *output).returncode != 0
    assert requirements.read_text(encoding="utf-8") == "previous evidence"
    wheel.write_bytes(b"changed")
    assert check().returncode != 0
    wheel.write_bytes(b"synthetic wheel")
    second = directory / "sdetkit-0.1.0-py3-none-any.whl"
    second.write_bytes(wheel.read_bytes())
    assert check().returncode != 0
    wheel.unlink()
    assert check().returncode != 0
    second.unlink()
    assert check().returncode != 0


def test_pip_rejects_a_corpus_wheel_replaced_after_verification(
    tmp_path: Path, corpus_wheel: Path
) -> None:
    # A valid local wheel, including a path that needs URL encoding.
    info = "sdetkit-2.1.0.dist-info"
    with zipfile.ZipFile(corpus_wheel, "w") as archive:
        archive.writestr("sdetkit/__init__.py", "verified = True\n")
        archive.writestr(
            f"{info}/METADATA", "Metadata-Version: 2.1\nName: sdetkit\nVersion: 2.1.0\n\n"
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        records = []
        for name in archive.namelist():
            data = archive.read(name)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            records.append(f"{name},sha256={encoded},{len(data)}\n")
        archive.writestr(f"{info}/RECORD", "".join(records) + f"{info}/RECORD,,\n")

    digest = hashlib.sha256(corpus_wheel.read_bytes()).hexdigest()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    requirements = tmp_path / "corpus-requirements.txt"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "scripts/check_corpus_install.py"),
            "verify",
            str(corpus_wheel.parent),
            "--requirements",
            str(requirements),
        ],
        env={**os.environ, "SOURCE_SHA": sha, "WHEEL_SHA256": digest},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert requirements.read_text(encoding="utf-8") == (
        f"{corpus_wheel.as_uri()} --hash=sha256:{digest}\n"
    )

    def install(target: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "--isolated",
                "--disable-pip-version-check",
                "install",
                "--no-cache-dir",
                "--target",
                str(target),
                *_CORPUS_WHEEL_FLAGS.split(),
                "-r",
                str(requirements),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    accepted = install(tmp_path / "valid")
    assert accepted.returncode == 0, accepted.stderr
    package = tmp_path / "valid/sdetkit/__init__.py"
    assert package.read_text(encoding="utf-8") == "verified = True\n"
    origin = json.loads((tmp_path / "valid" / info / "direct_url.json").read_text(encoding="utf-8"))
    assert origin["archive_info"]["hashes"]["sha256"] == digest
    # Keep the same name and a readable archive, but change the verified bytes.
    with zipfile.ZipFile(corpus_wheel, "a") as archive:
        archive.comment = b"replacement"
    changed = hashlib.sha256(corpus_wheel.read_bytes()).hexdigest()
    assert changed != digest
    rejected = install(tmp_path / "rejected")
    assert rejected.returncode != 0
    assert digest in rejected.stderr and changed in rejected.stderr
    assert not (tmp_path / "rejected/sdetkit").exists()


def test_corpus_checks_pip_origin_version_and_actual_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = runpy.run_path(str(ROOT / "scripts/check_corpus_install.py"))["check_installed"]
    info = tmp_path / "sdetkit-2.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: sdetkit\nVersion: 2.1.0\n", encoding="utf-8")
    (info / "RECORD").write_text("sdetkit/__init__.py,,\n", encoding="utf-8")
    dist = importlib.metadata.PathDistribution(info)
    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: dist)
    package = ModuleType("sdetkit")
    package.__file__ = str(tmp_path / "sdetkit/__init__.py")
    (tmp_path / "sdetkit").mkdir()
    Path(package.__file__).touch()
    monkeypatch.setitem(sys.modules, "sdetkit", package)
    digest = "a" * 64
    with pytest.raises(SystemExit, match="pip"):
        check("2.1.0", digest)
    (info / "direct_url.json").write_text(
        json.dumps({"archive_info": {"hashes": {"sha256": digest}}}), encoding="utf-8"
    )
    check("2.1.0", digest)
    with pytest.raises(SystemExit, match="pyproject"):
        check("0.1.0", digest)
    with pytest.raises(SystemExit, match="pip"):
        check("2.1.0", "b" * 64)
    package.__file__ = str(tmp_path / "src/sdetkit/__init__.py")
    with pytest.raises(SystemExit, match="outside"):
        check("2.1.0", digest)


def test_each_release_check_can_read_the_pinned_history() -> None:
    for entry in fc.load_corpus(CORPUS):
        assert entry.full_history or entry.version_tag is not None, entry.name


def test_commander_has_a_seeded_node_runner_without_moving_the_other_projects() -> None:
    workflow = _workflow()
    steps = workflow["jobs"]["corpus"]["steps"]
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"]["node-version"] == (
        "${{ matrix.name == 'commander' && env.COMMANDER_NODE_VERSION || env.NODE_VERSION }}"
    )
    env = workflow["env"]
    assert env["NODE_VERSION"] == "22"
    version = env["COMMANDER_NODE_VERSION"]
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    assert tuple(map(int, version.split("."))) >= (26, 1, 0)
    assert f"Node {version}" in CORPUS.read_text(encoding="utf-8")


def test_requests_installs_the_ruff_version_its_pre_commit_hooks_use() -> None:
    requests = next(r for r in fc.load_corpus(CORPUS) if r.name == "requests")
    pin = "ruff==0.16.4"
    assert pin in " ".join(requests.install).split()
    constraints = fc.constraints_path(CORPUS, requests.name)
    assert pin in constraints.read_text(encoding="utf-8").splitlines()


def test_each_rust_entry_gets_the_dated_shuffle_toolchain() -> None:
    workflow = _workflow()
    steps = workflow["jobs"]["corpus"]["steps"]
    nightly = workflow["env"]["RUST_SHUFFLE_TOOLCHAIN"]
    assert re.fullmatch(r"nightly-\d{4}-\d\d-\d\d", nightly)
    [setup] = [s for s in steps if "$RUST_SHUFFLE_TOOLCHAIN" in s.get("run", "")]
    rust = {entry.name for entry in fc.load_corpus(CORPUS) if entry.ecosystem == "rust"}
    assert {"semver", "cfg-if"} <= rust
    assert setup["if"] == " || ".join(f"matrix.name == '{name}'" for name in sorted(rust))
    assert 'rustup toolchain install "$RUST_SHUFFLE_TOOLCHAIN"' in setup["run"]
    assert "rustup default" not in setup["run"]
    assert any('rustup default "$RUST_VERSION"' in s.get("run", "") for s in steps)
    for entry in fc.load_corpus(CORPUS):
        configured = fc.corpus_env(entry, {}).get("SDETKIT_RUST_SHUFFLE_TOOLCHAIN")
        assert configured == (nightly if entry.name in rust else None), entry.name


def test_the_corpus_names_the_toolchains_the_workflow_sets_up() -> None:
    env = _workflow()["env"]
    header = CORPUS.read_text(encoding="utf-8")

    for label, key in (
        ("Python", "PYTHON_VERSION"),
        ("Node", "NODE_VERSION"),
        ("Go", "GO_VERSION"),
        ("Rust", "RUST_VERSION"),
    ):
        assert f"{label} {env[key]}" in header, key


@pytest.mark.parametrize(
    ("name", "rules"),
    [
        ("attrs", {"security.SEC_DANGEROUS_EVAL", "security.SEC_INSECURE_DESERIALIZATION"}),
        ("httpx", {"security.SEC_WEAK_HASH", "doctor.clean_tree"}),
        ("requests", {"security.SEC_NETWORK_TIMEOUT", "security.SEC_WEAK_HASH"}),
    ],
)
def test_reviewed_calls_remain_visible_in_both_profiles(name: str, rules: set[str]) -> None:
    entry = next(item for item in fc.load_corpus(CORPUS) if item.name == name)
    record = json.loads(fc.expected_path(CORPUS, name).read_text(encoding="utf-8"))
    for label in ("attack", "attack_release"):
        report = record[label]
        assert entry.hand_checked == "SHIP"
        if label == "attack_release" and name in _ADVISORY_BLOCKERS:
            assert report == _reviewed_release(record)
        else:
            assert report["decision"] == "SHIP"
            assert report["exit_code"] == 0
            assert all(lane["status"] == "passed" for lane in report["lanes"])
        assert rules <= {
            f["rule_id"]
            for lane in report["lanes"]
            for f in lane["findings"]
            if f["severity"] == "minor"
        }


def test_advisories_require_consent_for_the_specific_public_release_trial(monkeypatch):
    import dataclasses

    monkeypatch.setenv("SDETKIT_ONLINE", "1")
    entries = fc.load_corpus(CORPUS)
    assert {r.name for r in entries if r.online_advisories} == {
        "click",
        "attrs",
        "httpx",
        "typer",
        "commander",
        "semver",
        "commons-cli",
        "cfg-if",
        "zek",
        "influxql",
    }
    for entry in entries:
        offline = dataclasses.replace(entry, online_advisories=False)
        assert "SDETKIT_ONLINE" not in fc.corpus_env(entry)
        for label, args in fc.SDETKIT_RUNS:
            assert fc.trial_args(offline, label, args) == args
            enabled = label == "attack-release" and entry.online_advisories
            assert fc.trial_args(entry, label, args) == (
                args + ("--online-advisories",) if enabled else args
            )
        if entry.online_advisories:
            assert fc._source(entry) != fc._source(offline)


def test_custom_corpus_environment_cannot_enable_both_services() -> None:
    import dataclasses

    entry = dataclasses.replace(fc.load_corpus(CORPUS)[0], env={"SDETKIT_ONLINE": "1"})
    assert "SDETKIT_ONLINE" not in fc.corpus_env(entry)


@pytest.mark.parametrize(
    "fault",
    [
        "absent",
        "wrong_lane",
        "bad_digest",
        "empty_inventory",
        "failed",
        "duplicated",
        "no_opt_in",
        "none",
    ],
)
def test_online_trial_replay_requires_one_completed_advisory_scan(tmp_path: Path, fault: str):
    import dataclasses

    corpus, out = _corpus_with_raw(tmp_path)
    [entry] = fc.load_corpus(corpus)
    entry = dataclasses.replace(entry, online_advisories=True)
    raw = out / "raw"
    manifest = raw / "x.run.json"
    run = json.loads(manifest.read_bytes())
    run["source"] = fc._source(entry)
    path = raw / "x.attack-release.json"
    report = json.loads(path.read_bytes())
    tool = {
        "command": ["security", "scan"] + ([] if fault == "no_opt_in" else ["--online"]),
        "rc": 2 if fault == "failed" else 0,
        "osv_inventory_sha256": "x" * 64 if fault == "bad_digest" else "f" * 64,
    }
    if fault == "empty_inventory":
        from sdetkit import osv

        tool["osv_inventory_sha256"] = osv.inventory_digest([])
    report["lanes"][0 if fault == "wrong_lane" else 1]["tool_runs"] = (
        [] if fault == "absent" else [tool] * (2 if fault == "duplicated" else 1)
    )
    path.write_text(json.dumps(report))
    run["report_sha256"]["attack-release"] = fc._digest(path.read_bytes())
    manifest.write_text(json.dumps(run))
    if fault == "none":
        assert fc.reduce_entry(entry, out)["attack_release"]["decision"] == "NO_SHIP"
    else:
        with pytest.raises(fc.CorpusError, match="advisory"):
            fc.reduce_entry(entry, out)
