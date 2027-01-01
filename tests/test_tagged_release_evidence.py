from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.test_release_candidate_qualification_evidence import ROOT, _evidence, _manifest, _module

WORKFLOW = ROOT / ".github/workflows/release.yml"


def _validation_command() -> list[str]:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    job = jobs["qualify-wheel"]
    assert "qualify-wheel" in jobs["attest-github"]["needs"]
    assert not job.get("continue-on-error")
    step = next(s for s in job["steps"] if s.get("name") == "Run exact-wheel repository gates")
    assert "if" not in step and not step.get("continue-on-error")
    commands = step["run"].replace("\\\n", " ").strip().splitlines()
    assert "mkdir -p build && mkdir build/release-qualification" in commands
    assert "-m sdetkit doctor" in commands[-2]
    args = shlex.split(commands[-1])
    assert args[:3] == [
        "$RUNNER_TEMP/release-venv/bin/python",
        "scripts/build_release_candidate_qualification.py",
        "check-reports",
    ]
    return args[2:]


def test_tagged_release_uses_the_verified_distribution_and_matrix_runtime() -> None:
    args = _validation_command()
    assert args[args.index("--distribution-manifest") + 1] == (
        "$RUNNER_TEMP/release-candidate/build/release/distribution-manifest.json"
    )
    assert args[args.index("--python-version") + 1] == "${{ matrix.python-version }}"
    assert args[args.index("--reports") + 1] == "build/release-qualification"


@pytest.mark.parametrize(
    ("case", "expected_error"),
    [
        ("complete", None),
        ("other-commit", "gate_fast must come from the clean candidate commit"),
        ("skipped", "gate_release has a failed, skipped or invalid step"),
        ("review", "gate_release must be a completed strict gate"),
        ("empty-doctor", "doctor ran no checks"),
        ("substituted-check", "doctor must pass stdlib_shadowing"),
        ("skipped-required", "doctor must pass stdlib_shadowing"),
        ("contradictory-judgment", "doctor judgment"),
        ("contradictory-count", "doctor check totals"),
        ("unreported-check", "doctor check selection"),
        ("unavailable-pass", "doctor check totals"),
        ("conflicts", "doctor judgment"),
        ("wrong-python", "doctor must report sdetkit"),
        ("missing", "cannot read doctor qualification evidence"),
        ("malformed", "Expecting value"),
        ("duplicate-key", "duplicate JSON key"),
        ("contradictory-gate", "gate_fast must be a completed strict gate"),
        ("wrong-gate-source", "gate_release must be a completed strict gate"),
        ("next-review", "gate_release must be a completed strict gate"),
        ("nested-incomplete", "gate_release has a failed, skipped or invalid step"),
        ("nested-review", "gate_release has a failed, skipped or invalid step"),
        ("nested-environment", "gate_release has a failed, skipped or invalid step"),
        ("nested-failure", "gate_release has a failed, skipped or invalid step"),
        ("contradictory-doctor", "doctor check totals"),
        ("failed-judgment", "doctor judgment"),
        ("malformed-quality", "doctor check totals"),
        ("empty-check-id", "doctor check is invalid"),
        ("invalid-step-marker", "gate_release has a failed, skipped or invalid step"),
        ("doctor-skipped-pass", "doctor check did not pass"),
        ("wrong-runtime", "qualification runtime does not match"),
        ("top-level-failure", "gate_release report did not pass"),
    ],
)
def test_tagged_report_validator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    expected_error: str | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = tmp_path / "runner temp"
    manifest = runner / "release-candidate/build/release/distribution-manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(_manifest()), encoding="utf-8")
    reports = tmp_path / "build/release-qualification"
    paths = _evidence(reports, "3.12")
    args = [
        arg.replace("$RUNNER_TEMP", str(runner)).replace("${{ matrix.python-version }}", "3.12")
        for arg in _validation_command()
    ]
    module = _module()
    # The normal test matrix includes interpreters outside the publishing matrix.
    module.sys = SimpleNamespace(version_info=SimpleNamespace(major=3, minor=12))
    if case == "complete":
        assert module.main(args) == 0
        assert not capsys.readouterr().out
        assert set(reports.iterdir()) == set(paths.values())
        return
    if case == "missing":
        paths["doctor"].unlink()
    elif case == "wrong-runtime":
        module.sys.version_info.minor = 11
    elif case == "duplicate-key":
        body = paths["doctor"].read_text(encoding="utf-8")
        paths["doctor"].write_text('{"ok":false,' + body[1:], encoding="utf-8")
    elif case == "malformed":
        paths["doctor"].write_text("not JSON", encoding="utf-8")
    else:
        data = {k: json.loads(p.read_text(encoding="utf-8")) for k, p in paths.items()}
        if case == "other-commit":
            data["gate_fast"]["provenance"]["head_sha"] = "c" * 40
        elif case == "skipped":
            data["gate_release"]["steps"][0]["skipped"] = True
        elif case == "contradictory-gate":
            data["gate_fast"]["verdict"]["source_decision"] = "BLOCKED"
        elif case == "wrong-gate-source":
            data["gate_release"]["verdict"]["source"] = "gate fast"
        elif case == "next-review":
            data["gate_release"]["next_action"] = {"decision": "REVIEW"}
        elif case.startswith("nested-"):
            data["gate_release"]["steps"][0].update(
                {
                    "nested-incomplete": {"decision": "NOT_RUN"},
                    "nested-review": {"review": "requires investigation"},
                    "nested-environment": {"environment_problem": "missing runner"},
                    "nested-failure": {"failure_reason": "collection failed"},
                }[case]
            )
        elif case == "contradictory-doctor":
            data["doctor"]["quality"] = {"failed_checks": 1, "passed_checks": 1}
        elif case == "malformed-quality":
            data["doctor"]["quality"] = {"passed_checks": True, "failed_checks": False}
        elif case == "empty-check-id":
            data["doctor"]["checks"] = {"": {"ok": True, "status": "pass"}}
        elif case == "invalid-step-marker":
            data["gate_release"]["steps"][0]["skipped"] = None
        elif case == "substituted-check":
            data["doctor"]["checks"] = {"ascii": {"status": "pass", "ok": True}}
        elif case == "skipped-required":
            data["doctor"]["checks"]["stdlib_shadowing"] = data["doctor"]["checks"]["deps"]
            data["doctor"]["checks"]["ascii"] = {"status": "pass", "ok": True}
        elif case == "contradictory-judgment":
            data["doctor"]["judgment"] = {
                "status": "pass",
                "contract_alignment": {"blocking": True, "workflow_ok": False},
            }
        elif case == "contradictory-count":
            data["doctor"]["quality"] = {"selected_checks": 2, "skipped_checks": 2}
        elif case == "unreported-check":
            data["doctor"]["selected_checks"] = ["stdlib_shadowing", "deps", "extra"]
        elif case == "unavailable-pass":
            data["doctor"]["quality"] = {"unavailable_check_ids": ["stdlib_shadowing"]}
        elif case == "conflicts":
            data["doctor"]["judgment"] = {"status": "pass", "contradictions": [{"id": "conflict"}]}
        elif case == "failed-judgment":
            data["doctor"]["judgment"] = {"status": "fail"}
        elif case == "doctor-skipped-pass":
            data["doctor"]["checks"]["stdlib_shadowing"]["skipped"] = True
        elif case == "top-level-failure":
            data["gate_release"]["ok"] = False
        elif case == "review":
            data["gate_release"]["verdict"]["decision"] = "REVIEW"
        elif case == "empty-doctor":
            del data["doctor"]["checks"]["stdlib_shadowing"]
        elif case == "wrong-python":
            data["doctor"]["python"]["version"] = "3.11.8"
        for key, path in paths.items():
            path.write_text(json.dumps(data[key]), encoding="utf-8")
    with pytest.raises(ValueError, match=expected_error):
        module.main(args)


@pytest.mark.parametrize(
    ("target", "fields"),
    [
        ("doctor", {"next_action": {"decision": "NO-SHIP"}}),
        ("doctor", {"next_action": {"decision": "CONTINUE", "first_failure": "deps"}}),
        ("doctor", {"next_action": None}),
        ("doctor", {"quality": {"pass_rate": 0}}),
        ("doctor", {"quality": {"highest_failure_severity": "high"}}),
        ("doctor", {"quality": {"failed_severity_breakdown": {"high": 1}}}),
        ("doctor", {"quality": {"failed_severity_breakdown": {"high": False}}}),
        ("doctor", {"quality": {"failed_severity_breakdown": None}}),
        ("stdlib_shadowing", {"shadow": ["json"]}),
        ("stdlib_shadowing", {"meta": {"shadow": ["json"]}}),
        ("stdlib_shadowing", {"meta": None}),
        ("gate_fast", {"next_action": {"decision": "CONTINUE", "first_failure": "pytest"}}),
        ("gate_release", {"next_action": {"decision": "CONTINUE", "classification": "failure"}}),
    ],
)
def test_passing_reports_cannot_retain_failure_details(
    tmp_path: Path, target: str, fields: dict[str, object]
) -> None:
    module = _module()
    reports = _evidence(tmp_path / "reports", "3.12")
    name = "doctor" if target == "stdlib_shadowing" else target
    path = reports[name]
    report = json.loads(path.read_text(encoding="utf-8"))
    record = report["checks"][target] if target == "stdlib_shadowing" else report
    record.update(fields)
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match=name):
        module._file_evidence(
            name, path, source_sha="a" * 40, version="1.2.0", python_version="3.12"
        )


def test_consistent_passing_doctor_details(tmp_path: Path) -> None:
    path = _evidence(tmp_path / "reports", "3.12")["doctor"]
    report = json.loads(path.read_text(encoding="utf-8"))
    report["checks"]["stdlib_shadowing"].update(shadow=[], meta={"shadow": []})
    report["next_action"] = {"decision": "CONTINUE", "classification": "", "first_failure": ""}
    report["quality"] = {
        "pass_rate": 100,
        "highest_failure_severity": "none",
        "failed_severity_breakdown": {"low": 0, "medium": 0, "high": 0},
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    evidence = _module()._file_evidence(
        "doctor", path, source_sha="a" * 40, version="1.2.0", python_version="3.12"
    )
    assert evidence["name"] == "doctor"
