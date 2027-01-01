"""Real upstream regressions are offline controls, separate from weekly qualification."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import check_field_regressions as regression
from scripts import field_corpus

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "field_corpus" / "corpus.toml"
SCRIPT = ROOT / "scripts" / "check_field_regressions.py"


def test_every_current_ecosystem_replays_a_recovery_and_a_regression(tmp_path: Path) -> None:
    run = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)
    assert result["status"] == "VERIFIED"
    assert result["scope"] == "archived_reports"
    assert result["release_authorized"] is False
    assert result["checkouts_verified"] is False
    cases = result["pairs"]
    assert {case["ecosystem"] for case in cases} >= {"python", "node", "go", "rust", "java", "cpp"}
    for case in cases:
        assert case["fixed"] and case["fixed"] == case["regressions"]
    assert not list(tmp_path.iterdir())


def test_fmt_precision_failures_and_normal_float_controls() -> None:
    [case] = [row for row in regression.check(CORPUS)["pairs"] if row["name"] == "fmt"]
    failures = [
        "format_test::format_long_double",
        "format_test::high_precision_long_double",
        "format_test::precision",
        "format_test::runtime_precision",
    ]
    assert case["ecosystem"] == "cpp" and case["repair"] == "production"
    assert case["fixed"] == case["regressions"] == failures
    for side in ("parent", "child"):
        report = regression.read_report(CORPUS.parent / "regressions" / "fmt" / f"{side}.xml")
        assert report.outcomes == {
            "format_test::format_double": "passed",
            "format_test::format_float": "passed",
            **dict.fromkeys(failures, "failed" if side == "parent" else "passed"),
        }


def test_maven_parameterized_cases_are_distinct_and_the_control_stays_green() -> None:
    cases = regression.check(CORPUS)["pairs"]
    case = next(row for row in cases if row["name"] == "commons-lang")
    prefix = "org.apache.commons.lang3.reflect.TypeUtilsTest::testTypesSatisfyVariablesBoundWith"
    expected = [f"{prefix}ExternalTypeVariable(ParameterizedType)[{i}]" for i in (1, 2)]
    assert case["repair"] == "production"
    assert case["fixed"] == case["regressions"] == expected
    for side in ("parent", "child"):
        report = regression.read_report(
            CORPUS.parent / "regressions" / "commons-lang" / f"{side}.xml"
        )
        assert report.outcomes == {
            prefix + "StaticNestedClass": "passed",
            **dict.fromkeys(expected, "failed" if side == "parent" else "passed"),
        }


def test_weekly_entries_are_unaffected_by_the_opt_in_catalog(tmp_path: Path) -> None:
    rows = field_corpus.load_corpus(CORPUS)
    weekly = tmp_path / "corpus.toml"
    weekly.write_text(CORPUS.read_text().split("[[regression_pair]]")[0], encoding="utf-8")
    assert field_corpus.load_corpus(weekly) == rows
    plan = subprocess.run(
        [sys.executable, "-IS", str(ROOT / "scripts" / "field_corpus.py"), "--list-json"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(plan.stdout) == [row.name for row in rows]
    assert {"execa", "commons-lang"}.isdisjoint(row.name for row in rows)


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    shutil.copytree(CORPUS.parent / "regressions", tmp_path / "regressions")
    return Path(shutil.copy(CORPUS, tmp_path))


def _replace(path: Path, old: str, new: str) -> None:
    source = path.read_text(encoding="utf-8")
    assert old in source
    path.write_text(source.replace(old, new, 1), encoding="utf-8")


def _rehash(corpus: Path, file: Path, change: Callable[[Path], None]) -> None:
    previous = hashlib.sha256(file.read_bytes()).hexdigest()
    change(file)
    field = "report_sha256" if file.suffix == ".xml" else "capture_sha256"
    current = hashlib.sha256(file.read_bytes()).hexdigest()
    _replace(corpus, f'{field} = "{previous}"', f'{field} = "{current}"')


def test_deleting_a_whole_pair_cannot_silently_reduce_coverage(corpus: Path) -> None:
    text = corpus.read_text()
    start = text.index('[[regression_pair]]\nname = "thiserror"')
    end = text.find("[[regression_pair]]", start + 1)
    corpus.write_text(text[:start] + (text[end:] if end != -1 else ""), encoding="utf-8")
    shutil.rmtree(corpus.parent / "regressions" / "thiserror")
    with pytest.raises(ValueError, match="missing.*rust"):
        regression.check(corpus)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('name = "execa"', 'name = "click"'),
        ('name = "execa"', 'name = "../click"'),
        ('name = "execa"', 'name = "execa"\nextra = 1'),
        ("controls = []", 'controls = ["test::stdin can share a ReadableStream with stdio[*]"]'),
        ('repair = "production"', 'repair = "other"'),
        ('repair = "production"', 'repair = "test_fixture"'),
        ('failures = ["tests/compiletest.rs::ui"]', "failures = []"),
        ('parent = "dac83474', 'parent = "aac83474'),
        ('child = "ba1c4cf8', 'child = "ba1c4cf'),
    ],
)
def test_invalid_or_overlapping_catalog_entries(corpus: Path, old: str, new: str) -> None:
    _replace(corpus, old, new)
    with pytest.raises(ValueError):
        regression.check(corpus)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("exit_code = 101", "exit_code = 1"),
        ("exit_code = 101", "exit_code = -1"),
        ("exit_code = 0", "exit_code = false"),
        ("exit_code = 0", "exit_code = 1"),
        ('parent = "d429', 'parent = "aa29'),
        ("/dtolnay/thiserror/actions", "/other/thiserror/actions"),
        ("158279414353", "158278277207"),
        ('tree = "46bbf', 'tree = "xxbbf'),
    ],
)
def test_contradictions_even_with_a_matching_capture_digest(
    corpus: Path, old: str, new: str
) -> None:
    capture = corpus.parent / "regressions" / "thiserror" / "capture.toml"
    _rehash(corpus, capture, lambda path: _replace(path, old, new))
    with pytest.raises(ValueError, match="thiserror"):
        regression.check(corpus)


@pytest.mark.parametrize("file", ["capture.toml", "parent.xml", "child.xml"])
@pytest.mark.parametrize("kind", ["missing", "stale", "empty", "linked"])
def test_incomplete_inputs_are_never_accepted(corpus: Path, file: str, kind: str) -> None:
    target = corpus.parent / "regressions" / "click" / file
    if kind == "missing":
        target.unlink()
    elif kind == "empty":
        target.write_bytes(b"")
    elif kind == "linked":
        duplicate = target.rename(target.with_suffix(".copy"))
        try:
            target.symlink_to(duplicate)
        except OSError:
            pytest.skip("symlink unavailable")
    else:
        target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="click"):
        regression.check(corpus)


@pytest.mark.parametrize(
    ("side", "old", "new"),
    [
        ("parent", "<failure />", "<error />"),
        ("parent", "<failure />", "<skipped />"),
        ("parent", "<failure />", ""),
        ("parent", 'name="ui"', 'name="unrelated"'),
        ("parent", 'tests="1"', 'tests="2"'),
        ("child", 'name="ui" />', 'name="ui"><skipped /></testcase>'),
        ("child", 'name="ui" />', 'name="ui"><failure message="again" /></testcase>'),
    ],
)
def test_other_outcomes_cannot_prove_the_fix_even_when_rehashed(
    corpus: Path, side: str, old: str, new: str
) -> None:
    directory = corpus.parent / "regressions" / "thiserror"

    def change(capture: Path) -> None:
        _rehash(capture, directory / f"{side}.xml", lambda path: _replace(path, old, new))

    _rehash(corpus, directory / "capture.toml", change)
    reason = (
        "inconsistent tests count" if old == 'tests="1"' else f"{side}: wrong test IDs or results"
    )
    with pytest.raises(ValueError, match=f"thiserror: {reason}"):
        regression.check(corpus)


def test_comparator_must_detect_the_reverse_regression(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    compare = regression.compare_reports

    def always_green(*args: Any) -> dict[str, Any]:
        report = compare(*args)
        report["status"] = "VERIFIED"
        return report

    monkeypatch.setattr(regression, "compare_reports", always_green)
    with pytest.raises(regression.ComparisonError, match="regressions"):
        regression.check(CORPUS)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    assert regression.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "FAILED" and "regressions" in result["reason"]
    assert result["next_action"] and not result["release_authorized"]


def test_bad_capture_cli_explains_the_blocker(corpus: Path) -> None:
    (corpus.parent / "regressions" / "click" / "parent.xml").unlink()
    run = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--corpus", str(corpus)],
        capture_output=True,
        text=True,
        check=False,
    )
    result = json.loads(run.stdout)
    assert run.returncode == 2 and result["status"] == "INCOMPLETE"
    assert "click" in result["reason"] and "parent" in result["reason"]
    assert result["next_action"] and not result["release_authorized"]
    assert str(corpus.parent) not in run.stdout


def test_real_git_objects_must_form_a_direct_pair(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], text=True, capture_output=True, check=True
        ).stdout.strip()

    git("init", "-q")
    commits = []
    for n in range(3):
        (tmp_path / "data").write_text(str(n), encoding="utf-8")
        git("add", "data")
        git(
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test"
        )
        commits.append(git("rev-parse", "HEAD"))
    rev = {"commit": commits[2], "tree": git("rev-parse", "HEAD^{tree}"), "parent": commits[1]}
    regression.verify_commit(tmp_path, rev)
    with pytest.raises(ValueError, match="direct"):
        regression.verify_commit(tmp_path, {**rev, "parent": commits[0]})
    with pytest.raises(ValueError, match="tree"):
        regression.verify_commit(tmp_path, {**rev, "tree": git("rev-parse", "HEAD~1^{tree}")})
    with pytest.raises(ValueError, match="cannot read"):
        regression.verify_commit(tmp_path, {**rev, "commit": "f" * 40})


@pytest.mark.parametrize(
    "fault", ["inconsistent", "repeated_failures", "status", "counts", "digest"]
)
def test_contradictory_comparisons_are_rejected(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    compare = regression.compare_reports

    def tampered(*args: Any) -> dict[str, Any]:
        report = compare(*args)
        if fault in {"inconsistent", "repeated_failures"}:
            report[fault] = ["unexpected"]
        elif fault == "status":
            report["runs"][0]["status"] = "NOT_RUN"
        elif fault == "counts":
            report["base"]["counts"]["failed"] = 0
        else:
            report["runs"][0]["files"][0]["sha256"] = "0" * 64
        return report

    monkeypatch.setattr(regression, "compare_reports", tampered)
    with pytest.raises(ValueError):
        regression.check(CORPUS)


def test_git_environment_cannot_substitute_another_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alt = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(alt)], check=True)
    root = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(root)], check=True)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(alt), *args], capture_output=True, check=True, text=True
        ).stdout.strip()

    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--allow-empty",
        "-qm",
        "test",
    )
    rev = {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}")}
    monkeypatch.setenv("GIT_DIR", str(alt / ".git"))
    with pytest.raises(ValueError, match="cannot read"):
        regression.verify_commit(root, rev)
