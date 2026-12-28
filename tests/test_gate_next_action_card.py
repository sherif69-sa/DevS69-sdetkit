from __future__ import annotations

import json
from pathlib import Path

from sdetkit import gate


def test_gate_next_action_card_for_pytest_failure() -> None:
    payload = {
        "profile": "fast",
        "ok": False,
        "failed_steps": ["pytest"],
        "recommendations": [
            "Inspect doctor evidence first: python -m sdetkit doctor --format json --out build/doctor.json."
        ],
        "steps": [
            {
                "id": "pytest",
                "ok": False,
                "rc": 1,
                "stdout": "FAILED tests/test_release_contract.py::test_wheel_smoke\n",
                "stderr": "",
            }
        ],
    }

    card = gate._next_action_card(payload)

    assert card["decision"] == "NO-SHIP"
    assert card["classification"] == "test"
    assert card["first_failure"] == "FAILED tests/test_release_contract.py::test_wheel_smoke"
    assert card["affected_file"] == "tests/test_release_contract.py"
    assert "pytest" in card["next_command"]
    assert "tests/test_release_contract.py" in card["next_command"]
    assert card["authority"] == "review-first"


def test_gate_next_action_card_fails_closed_without_log_evidence() -> None:
    payload = {
        "profile": "fast",
        "ok": False,
        "failed_steps": ["mypy"],
        "recommendations": ["python -m mypy src"],
        "steps": [{"id": "mypy", "ok": False, "rc": 1, "stdout": "", "stderr": ""}],
    }

    card = gate._next_action_card(payload)

    assert card["decision"] == "NO-SHIP"
    assert card["classification"] == "unknown"
    assert card["first_failure"] == "mypy"
    assert card["affected_file"] == ""
    assert card["next_command"] == "python -m mypy src"
    assert card["authority"] == "review-first"


def test_gate_next_action_card_for_passing_fast_gate_does_not_claim_ship() -> None:
    payload = {
        "profile": "fast",
        "ok": True,
        "failed_steps": [],
        "steps": [{"id": "ruff", "ok": True, "rc": 0, "stdout": "", "stderr": ""}],
    }

    card = gate._next_action_card(payload)

    assert card["decision"] == "CONTINUE"
    assert card["classification"] == ""
    assert card["first_failure"] == ""
    assert card["affected_file"] == ""
    assert card["next_command"] == (
        "python -m sdetkit gate release --format json --out build/release-preflight.json"
    )
    assert card["authority"] == "review-first"


def test_gate_next_action_card_for_passing_release_gate_points_to_doctor() -> None:
    payload = {
        "profile": "release",
        "ok": True,
        "failed_steps": [],
        "steps": [],
    }

    card = gate._next_action_card(payload)

    assert card["decision"] == "CONTINUE"
    assert card["next_command"] == "python -m sdetkit doctor --format json --out build/doctor.json"
    assert card["authority"] == "review-first"


def test_gate_fast_json_includes_next_action_card(monkeypatch, tmp_path: Path, capsys) -> None:
    def fake_run(cmd: list[str], cwd: Path) -> dict[str, object]:
        return {
            "cmd": cmd,
            "rc": 1,
            "ok": False,
            "duration_ms": 1,
            "stdout": "FAILED tests/test_release_contract.py::test_wheel_smoke\n",
            "stderr": "",
        }

    monkeypatch.setattr(gate, "_run", fake_run)
    (tmp_path / "tests").mkdir()
    monkeypatch.chdir(tmp_path)

    rc = gate.main(
        ["fast", "--format", "json", "--no-doctor", "--no-ci-templates", "--no-ruff", "--no-mypy"]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    card = payload["next_action"]
    assert card["decision"] == "NO-SHIP"
    assert card["affected_file"] == "tests/test_release_contract.py"
    assert card["authority"] == "review-first"


def test_gate_fast_text_includes_next_action_card(monkeypatch, tmp_path: Path, capsys) -> None:
    def fake_run(cmd: list[str], cwd: Path) -> dict[str, object]:
        return {
            "cmd": cmd,
            "rc": 1,
            "ok": False,
            "duration_ms": 1,
            "stdout": "FAILED tests/test_release_contract.py::test_wheel_smoke\n",
            "stderr": "",
        }

    monkeypatch.setattr(gate, "_run", fake_run)
    (tmp_path / "tests").mkdir()
    monkeypatch.chdir(tmp_path)

    rc = gate.main(
        ["fast", "--format", "text", "--no-doctor", "--no-ci-templates", "--no-ruff", "--no-mypy"]
    )
    assert rc == 2
    text = capsys.readouterr().out
    assert text.startswith("SDETKit gate fast: NO_SHIP\n")
    # The file is in the failure already, so the line does not repeat it.
    assert "first failure (test): FAILED tests/test_release_contract.py::test_wheel_smoke\n" in text
    assert "next: cd " in text
    assert " -m pytest -q tests/test_release_contract.py::test_wheel_smoke" in text


def test_followup_retains_external_root_and_check_interpreter(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = tmp_path / "repo with spaces"
    root.mkdir()
    (root / "tests").mkdir()
    (root / "tests/test_calc.py").write_text("def test_add():\n    assert 2 + 3 == 6\n")
    payload = {
        "root": str(root),
        "environment": {"python": sys.executable},
        "profile": "fast",
        "ok": False,
        "failed_steps": ["pytest"],
        "steps": [
            {
                "id": "pytest",
                "ok": False,
                "rc": 1,
                "stdout": "FAILED tests/test_calc.py::test_add - assert 5 == 6",
                "stderr": "",
            }
        ],
    }
    card = gate._next_action_card(payload)
    result = subprocess.run(
        ["sh", "-c", card["next_command"]], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAILED tests/test_calc.py::test_add" in result.stdout
    assert "file or directory not found" not in result.stderr
    assert sys.executable in card["next_command"]
    assert card["classification"] == "test"


def test_gate_external_repo_next_command_replays_actual_failure(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = tmp_path / "external repo"
    root.mkdir()
    (root / "tests").mkdir()
    (root / "tests/test_arithmetic.py").write_text("def test_total():\n    assert 2 + 3 == 6\n")
    report = tmp_path / "gate.json"
    rc = gate.main(
        [
            "fast",
            "--root",
            str(root),
            "--only",
            "pytest",
            "--python",
            sys.executable,
            "--format",
            "json",
            "--out",
            str(report),
        ]
    )
    assert rc == 2
    payload = json.loads(report.read_text())
    assert payload["verdict"]["decision"] == "NO_SHIP"
    replay = subprocess.run(
        ["sh", "-c", payload["next_action"]["next_command"]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert replay.returncode == 1, replay.stdout + replay.stderr
    assert "FAILED tests/test_arithmetic.py::test_total" in replay.stdout
    assert "file or directory not found" not in replay.stderr


def test_gate_followup_replays_parameter_id_with_spaces(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = tmp_path / "param repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests/test_total.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('total', [6], ids=['two plus three'])\n"
        "def test_total(total):\n    assert 2 + 3 == total\n"
    )
    report = tmp_path / "gate.json"
    rc = gate.main(
        [
            "fast",
            "--root",
            str(root),
            "--only",
            "pytest",
            "--python",
            sys.executable,
            "--format",
            "json",
            "--out",
            str(report),
        ]
    )
    assert rc == 2
    payload = json.loads(report.read_text())
    command = payload["next_action"]["next_command"]
    replay = subprocess.run(["sh", "-c", command], cwd=tmp_path, capture_output=True, text=True)
    assert replay.returncode == 1, replay.stdout + replay.stderr
    assert "FAILED tests/test_total.py::test_total[two plus three]" in replay.stdout
    assert "no tests ran" not in replay.stdout


# --- several checks that could not run: one command sets all of them up ----------------------
#
# python-attrs/attrs in the field corpus: mypy is not installed and the tagless clone gave the
# project the version 0.1.dev1. The verdict kept only the first step's command, so the tag
# fetch that the pytest step named was lost and following the command left pytest NOT_RUN.

RERUN = "python -m sdetkit gate fast"


def _environment_step(step_id: str, next_command: str) -> dict[str, object]:
    return {
        "id": step_id,
        "ok": False,
        "rc": None,
        "stdout": "",
        "stderr": "",
        "environment_problem": f"{step_id} could not run here",
        "next_command": next_command,
    }


def _not_run_payload(*steps: dict[str, object]) -> dict[str, object]:
    return {
        "profile": "fast",
        "ok": False,
        "failed_steps": [str(step["id"]) for step in steps],
        "steps": list(steps),
    }


def _next_command(*commands: str) -> str:
    steps = [_environment_step(f"step{index}", command) for index, command in enumerate(commands)]
    payload = _not_run_payload(*steps)
    card = gate._next_action_card(payload)
    payload["next_action"] = card
    gate._attach_verdict(payload, source="gate fast", root=Path.cwd())
    verdict = payload["verdict"]
    assert isinstance(verdict, dict)
    assert card["decision"] == "NOT_RUN" and verdict["decision"] == "NOT_RUN"
    assert verdict["next_action"] == card["next_command"]
    return card["next_command"]


def test_two_environment_steps_give_one_command_that_sets_up_both_fetch_first() -> None:
    command = _next_command(
        f"uv sync --group mypy && {RERUN}",
        f"git fetch --tags --unshallow && uv sync --reinstall-package attrs && {RERUN}",
    )

    # One `uv sync` with both options: a second, bare `uv sync` would remove the mypy group
    # the first one installed, and a sync before the fetch would build the tagless version.
    assert command == (
        f"git fetch --tags --unshallow && uv sync --group mypy --reinstall-package attrs && {RERUN}"
    )
    assert command.count(RERUN) == 1


def test_a_single_environment_step_keeps_its_command() -> None:
    command = f"git fetch --tags --unshallow && uv sync --reinstall-package attrs && {RERUN}"

    assert _next_command(command) == command
    assert _next_command(command, command) == command


def test_pip_installs_come_after_the_environment_they_install_into() -> None:
    venv = "python -m venv .venv && .venv/bin/python -m pip install -e . -r requirements-dev.txt"

    command = _next_command(
        f".venv/bin/python -m pip install ruff==0.16.4 && {RERUN}", f"{venv} && {RERUN}"
    )

    assert command == f"{venv} && .venv/bin/python -m pip install ruff==0.16.4 && {RERUN}"


def test_uv_sync_comes_before_a_uv_pip_install_it_would_remove() -> None:
    command = _next_command(f"uv pip install ruff==0.16.4 && {RERUN}", f"uv sync && {RERUN}")

    assert command == f"uv sync && uv pip install ruff==0.16.4 && {RERUN}"


def test_a_folders_subshell_and_a_manual_step_stay_whole() -> None:
    command = _next_command(
        f"(cd web && npm ci) && {RERUN}",
        f"install go 1.23 or newer, then: {RERUN}",
        f"uv sync --group mypy && {RERUN}",
    )

    assert command == (
        f"install go 1.23 or newer, then: uv sync --group mypy && (cd web && npm ci) && {RERUN}"
    )


def test_an_environment_step_beside_a_code_failure_reads_no_ship_with_the_failures_command(
    tmp_path: Path,
) -> None:
    payload: dict[str, object] = {
        "profile": "fast",
        "ok": False,
        "failed_steps": ["mypy", "pytest"],
        "root": str(tmp_path),
        "steps": [
            _environment_step("mypy", f"uv sync --group mypy && {RERUN}"),
            {
                "id": "pytest",
                "ok": False,
                "rc": 1,
                "stdout": "FAILED tests/test_calc.py::test_add - assert 5 == 6",
                "stderr": "",
            },
        ],
    }

    card = gate._next_action_card(payload)
    payload["next_action"] = card
    gate._attach_verdict(payload, source="gate fast", root=tmp_path)

    verdict = payload["verdict"]
    assert isinstance(verdict, dict)
    assert (card["decision"], verdict["decision"]) == ("NO-SHIP", "NO_SHIP")
    assert "tests/test_calc.py::test_add" in card["next_command"]
    assert verdict["next_action"] == card["next_command"]
    assert "uv sync" not in card["next_command"]


def test_the_recommendations_set_up_every_check_that_could_not_run_in_one_command() -> None:
    steps = [
        _environment_step("mypy", f"uv sync --group mypy && {RERUN}"),
        _environment_step(
            "pytest", f"git fetch --tags && uv sync --reinstall-package a && {RERUN}"
        ),
    ]

    assert gate._fast_recommendations(steps, ["mypy", "pytest"]) == [
        f"git fetch --tags && uv sync --group mypy --reinstall-package a && {RERUN}"
    ]


def test_a_release_card_sets_up_its_steps_and_reruns_the_release() -> None:
    payload = {
        **_not_run_payload(
            _environment_step("gate_fast", f"uv sync --group mypy && {RERUN}"),
            _environment_step(
                "doctor_release", "uv pip install ruff==0.16.4 && python -m sdetkit doctor"
            ),
        ),
        "profile": "release",
    }

    card = gate._next_action_card(payload)

    assert card["next_command"] == (
        "uv sync --group mypy && uv pip install ruff==0.16.4 && python -m sdetkit gate release"
    )
