from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "first_proof.py"
_SPEC = importlib.util.spec_from_file_location("first_proof_script", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
first_proof = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = first_proof
_SPEC.loader.exec_module(first_proof)

_CONTRACT_PATH = _SCRIPT_PATH.with_name("check_first_proof_summary_contract.py")
_CONTRACT_SPEC = importlib.util.spec_from_file_location("first_proof_contract", _CONTRACT_PATH)
assert _CONTRACT_SPEC is not None and _CONTRACT_SPEC.loader is not None
first_proof_contract = importlib.util.module_from_spec(_CONTRACT_SPEC)
_CONTRACT_SPEC.loader.exec_module(first_proof_contract)


def test_first_proof_writes_decision_line_for_ship(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(first_proof, "_resolve_python", lambda _explicit: "python3.11")
    step_results = [
        first_proof.StepResult("gate-fast", ["cmd"], 0, "a.stdout.log", "a.stderr.log", "a.json"),
        first_proof.StepResult(
            "gate-release", ["cmd"], 0, "b.stdout.log", "b.stderr.log", "b.json"
        ),
        first_proof.StepResult("doctor", ["cmd"], 0, "c.stdout.log", "c.stderr.log", "c.json"),
    ]
    monkeypatch.setattr(first_proof, "_run_step", lambda **_kwargs: step_results.pop(0))

    rc = first_proof.main(["first_proof.py", "--out-dir", str(tmp_path)])
    assert rc == 0
    payload = json.loads((tmp_path / "first-proof-summary.json").read_text(encoding="utf-8"))
    assert payload["decision"] == "SHIP"
    assert payload["decision_line"] == "FIRST_PROOF_DECISION=SHIP"
    out = capsys.readouterr().out
    assert "FIRST_PROOF_DECISION=SHIP" in out


def test_first_proof_writes_decision_line_for_no_ship(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(first_proof, "_resolve_python", lambda _explicit: "python3.11")
    step_results = [
        first_proof.StepResult("gate-fast", ["cmd"], 0, "a.stdout.log", "a.stderr.log", "a.json"),
        first_proof.StepResult(
            "gate-release", ["cmd"], 1, "b.stdout.log", "b.stderr.log", "b.json"
        ),
        first_proof.StepResult("doctor", ["cmd"], 0, "c.stdout.log", "c.stderr.log", "c.json"),
    ]
    monkeypatch.setattr(first_proof, "_run_step", lambda **_kwargs: step_results.pop(0))

    rc = first_proof.main(["first_proof.py", "--strict", "--out-dir", str(tmp_path)])
    assert rc == 1
    payload = json.loads((tmp_path / "first-proof-summary.json").read_text(encoding="utf-8"))
    assert payload["decision"] == "NO_SHIP"
    assert payload["decision_line"] == "FIRST_PROOF_DECISION=NO_SHIP"
    # `make first-proof-verify` checks this summary next: the two scripts share the words.
    assert first_proof_contract.check_contract(payload) == []


def test_first_proof_release_dry_run_flag_is_forwarded(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(first_proof, "_resolve_python", lambda _explicit: "python3.11")
    captured_commands: list[list[str]] = []
    step_results = [
        first_proof.StepResult("gate-fast", ["cmd"], 0, "a.stdout.log", "a.stderr.log", "a.json"),
        first_proof.StepResult(
            "gate-release", ["cmd"], 0, "b.stdout.log", "b.stderr.log", "b.json"
        ),
        first_proof.StepResult("doctor", ["cmd"], 0, "c.stdout.log", "c.stderr.log", "c.json"),
    ]

    def _fake_run_step(**kwargs):
        command = kwargs.get("command")
        if isinstance(command, list):
            captured_commands.append(command)
        return step_results.pop(0)

    monkeypatch.setattr(first_proof, "_run_step", _fake_run_step)

    rc = first_proof.main(
        ["first_proof.py", "--release-dry-run", "--out-dir", str(tmp_path), "--format", "json"]
    )
    assert rc == 0
    gate_release_cmd = captured_commands[1]
    assert "--dry-run" in gate_release_cmd


def test_resolve_python_prefers_active_supported_interpreter(monkeypatch: object) -> None:
    import scripts.first_proof as first_proof

    monkeypatch.setattr(first_proof.sys, "executable", "/venv/bin/python")
    monkeypatch.setattr(
        first_proof,
        "_python_version_tuple",
        lambda candidate: (3, 11) if candidate == "/venv/bin/python" else (3, 12),
    )
    monkeypatch.setattr(first_proof, "which", lambda raw: f"/usr/bin/{raw}")

    assert first_proof._resolve_python(None) == "/venv/bin/python"


def test_resolve_python_falls_back_to_supported_python_when_active_is_too_old(
    monkeypatch: object,
) -> None:
    import scripts.first_proof as first_proof

    versions = {
        "/old/bin/python": (3, 10),
        "/usr/bin/python3.11": (3, 11),
    }

    monkeypatch.setattr(first_proof.sys, "executable", "/old/bin/python")
    monkeypatch.setattr(
        first_proof, "_python_version_tuple", lambda candidate: versions.get(candidate)
    )
    monkeypatch.setattr(
        first_proof,
        "which",
        lambda raw: "/usr/bin/python3.11" if raw == "python3.11" else None,
    )

    assert first_proof._resolve_python(None) == "/usr/bin/python3.11"
