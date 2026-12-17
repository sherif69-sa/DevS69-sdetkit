"""The field corpus: its file, the records scripts/field_corpus.py makes, and its workflow.

The script itself fetches real repositories and runs their tests, which only the weekly
workflow does. These tests hold what runs without the network: the corpus file and its
expected records agree, the reports reduce to the record they should, a record that differs
fails, and the workflow stays off pull requests.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "field_corpus" / "corpus.toml"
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


_GOOD = 'name = "x"\nurl = "https://example.invalid/x"\ncommit = "' + "a" * 40 + '"\n'


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_GOOD.replace("a" * 40, "abc123") + 'ecosystem = "go"\n', "40-character"),
        (_GOOD + 'ecosystem = "cobol"\n', "ecosystem must be one of"),
        (_GOOD.replace("https://", "http://") + 'ecosystem = "go"\n', "https://"),
        (_GOOD.replace('"x"', '"X Y"', 1) + 'ecosystem = "go"\n', "name must match"),
        (_GOOD + 'ecosystem = "go"\nbranch = "main"\n', "unknown keys branch"),
        (_GOOD + 'ecosystem = "go"\ninstall = "npm ci"\n', "install must be a list"),
    ],
)
def test_a_bad_entry_is_refused(tmp_path: Path, body: str, message: str) -> None:
    corpus = tmp_path / "corpus.toml"
    corpus.write_text("[[repository]]\n" + body, encoding="utf-8")

    with pytest.raises(fc.CorpusError, match=message):
        fc.load_corpus(corpus)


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
        "tool_runs": [{"command": ["/work/repo/.venv/bin/python"], "duration": 12.345, "rc": 0}],
        "findings": [],
        "evidence_dir": f"/home/me/.cache/sdetkit/projects/repo-0a1b2c/lanes/{lane}",
        "engine": {"name": "sdetkit", "version": "2.0.0", "installed": True},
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


def _corpus_with_raw(tmp_path: Path) -> tuple[Path, Path]:
    corpus = tmp_path / "corpus" / "corpus.toml"
    corpus.parent.mkdir()
    corpus.write_text("[[repository]]\n" + _GOOD + 'ecosystem = "python"\n', encoding="utf-8")
    raw = tmp_path / "out" / "raw"
    raw.mkdir(parents=True)
    (raw / "x.gate-fast.json").write_text(json.dumps(_gate_payload()), encoding="utf-8")
    (raw / "x.doctor.json").write_text(json.dumps(_doctor_payload()), encoding="utf-8")
    (raw / "x.attack.json").write_text(json.dumps(_attack_payload()), encoding="utf-8")
    (raw / "x.attack-release.json").write_text(
        json.dumps(_attack_payload("release")), encoding="utf-8"
    )
    run = {
        "exit_codes": {"gate-fast": 2, "doctor": 2, "attack": 2, "attack-release": 2},
        "paths": {"repo": ["/work/repo"]},
    }
    (raw / "x.run.json").write_text(json.dumps(run), encoding="utf-8")
    return corpus, tmp_path / "out"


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
        "| NO_SHIP (exit 2) | NOT_RUN (exit 2) | NO_SHIP (exit 2) | NO_SHIP (exit 2) | matches |"
        in summary
    )

    record["gate_fast"]["decision"] = "SHIP"
    expected.write_text(fc.render(record), encoding="utf-8")
    assert fc.main(args) == 1
    assert '+    "decision": "NO_SHIP"' in (out / "x.diff").read_text(encoding="utf-8")
    assert "**differs**" in (out / "summary.md").read_text(encoding="utf-8")


def test_update_records_the_installed_versions_beside_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus, out = _corpus_with_raw(tmp_path)
    frozen = fc.CONSTRAINTS_HEADER + "certifi==2026.1.1\nidna==3.11\n"
    (out / "constraints").mkdir()
    (out / "constraints" / "x.txt").write_text(frozen, encoding="utf-8")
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


def test_install_holds_a_python_project_at_its_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        calls.append((list(argv), dict(env)))
        if "venv" in argv:
            (tmp_path / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
            (tmp_path / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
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
    fc.install(entry, tmp_path, {"PATH": "/bin"}, "python3", log)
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


def test_run_entry_keeps_every_report_its_exit_code_and_its_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []
    codes = {"gate": 0, "doctor": 0, "attack": 1}

    def fake_run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> Any:
        calls.append(list(argv))
        out = Path(argv[argv.index("--out") + 1])
        profile = "release" if "release" in argv else "default"
        out.write_text(json.dumps({"decision": "REVIEW", "profile": profile}), encoding="utf-8")
        return fc.CommandResult(codes[argv[3]], "", "", 7.4)

    monkeypatch.setattr(fc, "fetch", lambda entry, dest, env: dest.mkdir(parents=True))
    monkeypatch.setattr(fc, "install", lambda *args, **kwargs: "")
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


# --- the workflow -----------------------------------------------------------------------------


def _workflow() -> dict[Any, Any]:
    payload = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_the_workflow_runs_weekly_and_by_hand_never_on_pull_requests() -> None:
    triggers = _workflow()[True]  # YAML 1.1 reads the `on` key as True

    assert set(triggers) == {"schedule", "workflow_dispatch"}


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
