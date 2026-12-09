"""One log parser and one entry point for a saved failure log (PRODUCT_PLAN.md 1.10).

`triage-ci` read only Python: on a Rust, Go, Java, .NET, C++ or JS/TS log it reported the CI
runner's last line ("Process completed with exit code 101") as a "real flake". The ecosystem
parser that `investigate failure` and `diagnose ci-log` use finds the first failing line, the
file and the command that reproduces it, so `triage-ci` uses it too. `investigate failure`
carries the triage, and `triage-ci` becomes its old name for one release.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from sdetkit import ci_failure_triage, cli, investigate
from sdetkit.failure_vector_adapters import extract_ecosystem_failure_vector

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ci_failures"
NON_PYTHON = sorted(
    path.parent.name
    for path in FIXTURES.glob("*/ci_log.txt")
    if extract_ecosystem_failure_vector(
        path.read_text(encoding="utf-8"), check="ci", environment="local_saved_evidence"
    ).ecosystem
    not in {"python", "unknown"}
)
EXPECTED = {
    "jest": "test_failure",
    "go_test": "test_failure",
    "cargo_test": "test_failure",
    "maven_test": "test_failure",
    "dotnet_xunit": "test_failure",
    "cpp_ctest_operator_proof": "test_failure",
    "eslint": "lint_failure",
    "cargo_clippy": "lint_failure",
    "go_vet": "lint_failure",
    "prettier_check": "formatting_drift",
    "typescript_tsc": "type_check_failure",
}


def _log(name: str) -> str:
    return (FIXTURES / name / "ci_log.txt").read_text(encoding="utf-8")


def test_the_fixtures_cover_every_ecosystem() -> None:
    assert len(NON_PYTHON) >= 15
    assert set(EXPECTED) <= set(NON_PYTHON)


@pytest.mark.parametrize("name", NON_PYTHON)
def test_triage_names_the_first_failure_of_a_non_python_log(name: str) -> None:
    text = _log(name)
    vector = extract_ecosystem_failure_vector(
        text, check="ci", environment="local_saved_evidence"
    ).vector

    report = ci_failure_triage.build_triage_report(text)

    assert report.classification not in {"ci_failure_real_flake", "product_bug", "unknown"}
    assert report.actual_failure == (vector.actual_failure or vector.first_failing_line)
    assert "Process completed with exit code" not in report.actual_failure
    assert report.likely_owner_files[: len(vector.affected_files[:1])] == tuple(
        vector.affected_files[:1]
    )
    assert report.verification_commands == (vector.local_repro_command,)
    assert report.confidence == "high"


@pytest.mark.parametrize(("name", "classification"), sorted(EXPECTED.items()))
def test_triage_classifies_by_what_failed(name: str, classification: str) -> None:
    assert ci_failure_triage.build_triage_report(_log(name)).classification == classification


def test_a_python_log_keeps_triage_s_python_rules() -> None:
    report = ci_failure_triage.build_triage_report(_log("pytest_assertion"))

    assert report.classification == "test_failure"
    assert report.actual_failure.startswith("tests/test_widget.py::test_widget_contract")


def _run(args: list[str]) -> tuple[object, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc: object = cli.main(args)
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("name", ["jest", "pytest_assertion", "unknown_wrapper"])
def test_investigate_failure_carries_the_triage(name: str) -> None:
    log = FIXTURES / name / "ci_log.txt"

    rc, out, _err = _run(["investigate", "failure", "--log", str(log)])

    assert rc == 0
    triage = json.loads(out)["triage"]
    expected = ci_failure_triage.as_payload(ci_failure_triage.build_triage_report(_log(name)))
    assert triage == json.loads(json.dumps(expected))


def test_investigate_failure_markdown_shows_the_triage() -> None:
    payload = investigate._payload_for_failure(_log("jest"))
    payload["triage"] = ci_failure_triage.as_payload(
        ci_failure_triage.build_triage_report(_log("jest"))
    )

    text = investigate.render_failure_markdown(payload)

    assert "## Triage" in text
    assert "- classification: **test_failure**" in text
    assert "npm test" in text


def test_triage_ci_still_runs_and_names_investigate_failure(tmp_path: Path) -> None:
    rc, out, err = _run(
        ["triage-ci", "--log", str(FIXTURES / "jest" / "ci_log.txt"), "--format", "json"]
    )

    assert rc == 0
    assert json.loads(out)["classification"] == "test_failure"
    assert err.splitlines() == [
        "deprecated: `sdetkit triage-ci` is `sdetkit investigate failure`; the old name goes in "
        "the next release."
    ]


def test_the_main_help_leaves_out_triage_ci() -> None:
    text = cli._build_root_parser().format_help()

    names = {
        line.split()[0] for line in text.splitlines() if line.startswith("    ") and line[4] != " "
    }
    assert "triage-ci" not in names
    assert "investigate" in names


def test_a_long_run_of_path_characters_parses_in_linear_time() -> None:
    # `[\w./-]+\.go` restarted at every character of a long token and rescanned it: a CI log
    # line of 20,000 dots took ten seconds in the Go, Java, JS, Rust, .NET and C++ patterns.
    import time

    line = "tests/" + "." * 100_000 + ".py::t FAILED"
    started = time.perf_counter()
    extract_ecosystem_failure_vector(line, check="ci", environment="local_saved_evidence")
    ci_failure_triage.build_triage_report(line + "\n" + line)
    assert time.perf_counter() - started < 2
