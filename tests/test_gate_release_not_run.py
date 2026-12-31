"""gate release keeps a nested gate fast NOT_RUN as NOT_RUN, not a failed step."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit.gates import gate, gate_config


def _go_module(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "go.mod").write_text("module example.com/shop\n\ngo 1.21\n", encoding="utf-8")
    (root / "add.go").write_text(
        "package shop\n\nfunc Add(a, b int) int { return a + b }\n", "utf-8"
    )
    return root


def _fast_without_go(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    """What `gate fast --format json` prints on a Go module where go is not installed."""

    with monkeypatch.context() as patch:
        patch.setattr(gate_config.shutil, "which", lambda name: None)
        gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json"])
    out = capsys.readouterr().out
    assert json.loads(out)["verdict"]["decision"] == "NOT_RUN"
    return out


def _release(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    results: dict[str, tuple[int, str]],
) -> tuple[int, dict[str, Any]]:
    """gate release with each sub-command faked: `results` maps `doctor`, `security` or
    `gate` to its exit code and stdout."""

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        rc, stdout = results.get(cmd[3], (0, ""))
        return {"cmd": cmd, "rc": rc, "ok": rc == 0, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)
    code = gate.main(["release", "--root", str(root), "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def test_a_gate_fast_that_could_not_run_makes_the_release_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _go_module(tmp_path / "uuid")
    fast = _fast_without_go(root, monkeypatch, capsys)
    fast_card = json.loads(fast)["next_action"]

    code, payload = _release(root, monkeypatch, capsys, {"gate": (2, fast)})

    assert code == 2
    assert payload["failed_steps"] == ["gate_fast"]
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"] == [
        f"gate_fast did not run against this repository: {fast_card['first_failure']}"
    ]
    assert "go is not installed" in fast_card["first_failure"]
    assert payload["next_action"]["decision"] == "NOT_RUN"
    assert payload["next_action"]["classification"] == "environment"
    assert payload["next_action"]["first_failure"] == fast_card["first_failure"]
    assert payload["next_action"]["next_command"] == fast_card["next_command"]
    [step] = [step for step in payload["steps"] if step["id"] == "gate_fast"]
    assert step["environment_problem"] == fast_card["first_failure"]


def test_a_failing_step_beside_it_keeps_the_release_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _go_module(tmp_path / "uuid")
    fast = _fast_without_go(root, monkeypatch, capsys)
    fast_card = json.loads(fast)["next_action"]

    _, payload = _release(
        root,
        monkeypatch,
        capsys,
        {"security": (1, "1 finding at or above high\n"), "gate": (2, fast)},
    )

    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert payload["verdict"]["reasons"] == [
        "step failed: code_scanning",
        f"gate_fast did not run against this repository: {fast_card['first_failure']}",
    ]
    assert payload["next_action"]["decision"] == "NO-SHIP"
    assert payload["next_action"]["first_failure"] != fast_card["first_failure"]


def test_a_gate_fast_that_found_a_failure_still_fails_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _go_module(tmp_path / "uuid")
    output = (
        "--- FAIL: TestAdd (0.00s)\n    add_test.go:9: got 3, want 4\n"
        "FAIL\nFAIL\texample.com/shop\t0.002s\n"
    )

    def go_test_fails(cmd: list[str], cwd: Path) -> dict[str, Any]:
        return {"cmd": cmd, "rc": 1, "ok": False, "stdout": output, "stderr": ""}

    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run", go_test_fails)
        patch.setattr(gate_config.shutil, "which", lambda name: f"/usr/bin/{name}")
        gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json"])
    fast = capsys.readouterr().out
    assert json.loads(fast)["verdict"]["decision"] == "NO_SHIP"

    code, payload = _release(root, monkeypatch, capsys, {"gate": (2, fast)})

    assert code == 2
    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert payload["verdict"]["reasons"] == ["step failed: gate_fast"]
    assert payload["next_action"]["classification"] == "test"
    assert "environment_problem" not in payload["steps"][-1]


def test_a_passing_step_whose_verdict_is_not_run_still_keeps_the_release_from_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _go_module(tmp_path / "uuid")
    fast = _fast_without_go(root, monkeypatch, capsys)

    _, payload = _release(root, monkeypatch, capsys, {"gate": (0, fast)})

    assert payload["failed_steps"] == []
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["next_action"]["decision"] == "NOT_RUN"
    assert "gate release: NOT_RUN" in gate._format_release_text(payload)


def test_release_shows_the_maven_review_instead_of_continuing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    summary = "[WARNING] Tests run: 67, Failures: 0, Errors: 0, Skipped: 10"

    def maven(cmd: list[str], cwd: Path) -> dict[str, Any]:
        assert cmd == ["mvn", "test"]
        return {"cmd": cmd, "rc": 0, "ok": True, "stdout": summary, "stderr": ""}

    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run", maven)
        patch.setattr(gate_config.shutil, "which", lambda name: name)
        assert (
            gate.main(["fast", "--only", "tests", "--root", str(tmp_path), "--format", "json"]) == 0
        )
    fast = capsys.readouterr().out
    assert json.loads(fast)["verdict"]["decision"] == "REVIEW"
    code, release = _release(tmp_path, monkeypatch, capsys, {"gate": (0, fast)})
    assert code == 0 and release["verdict"]["decision"] == "REVIEW"
    assert release["next_action"] == json.loads(fast)["next_action"]
    assert "gate release: SHIP" not in release["verdict"]["reasons"]
    assert "Skipped: 10" in " ".join(release["verdict"]["reasons"])
    text = gate._format_release_text(release)
    assert "gate release: REVIEW" in text and "[REVIEW] gate_fast" in text
    assert "Skipped: 10" in text and "mvn test" in text and "CONTINUE" not in text


def test_nested_review_without_a_usable_explanation_is_still_visible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fast = json.loads(_fast_without_go(_go_module(tmp_path), monkeypatch, capsys))
    fast.pop("next_action")
    fast["verdict"].update(decision="REVIEW", reasons=1)
    _, payload = _release(tmp_path, monkeypatch, capsys, {"gate": (0, json.dumps(fast))})
    assert payload["next_action"]["decision"] == "REVIEW"
    assert payload["next_action"]["first_failure"] == "gate_fast"
