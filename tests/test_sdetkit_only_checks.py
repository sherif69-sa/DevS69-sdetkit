"""Checks written for sdetkit's own repository judge a customer's project fairly (plan 1.9).

Each one either checks something any project can have, or, on a project that is not sdetkit,
does not run and says why: "sdetkit-internal check, not applicable". A check that did not run
neither passes nor fails.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import doctor
from sdetkit.gates.project_env import SDETKIT_SOURCE, ProjectPython
from sdetkit.maintenance import cli as maintenance_cli
from sdetkit.repo_model import SDETKIT_INTERNAL, build_repo_model, is_sdetkit_source
from tests.planted_slice import clean_env

TEMPLATES = Path(doctor.__file__).resolve().parent / "templates" / "enterprise_python"


def _project(root: Path, name: str = "calc") -> Path:
    (root / "src" / name).mkdir(parents=True)
    (root / "src" / name / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    return root


def _doctor_json(root: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "doctor", *args, "--format", "json"],
        cwd=root,
        env={**clean_env(), "SDETKIT_CACHE_DIR": str(root.parent / "cache")},
        capture_output=True,
        text=True,
        timeout=300,
    )
    return proc.returncode, json.loads(proc.stdout)


def test_only_sdetkit_s_own_pyproject_is_sdetkit(tmp_path: Path) -> None:
    assert is_sdetkit_source(_project(tmp_path / "a", "sdetkit"))
    assert not is_sdetkit_source(_project(tmp_path / "b", "calc"))
    assert not is_sdetkit_source(tmp_path)


# doctor --repo: bootstrap.sh, ci.sh, quality.sh, security.sh and check_repo_layout.py are
# sdetkit's own scripts.
def test_doctor_repo_does_not_run_on_a_customer_project(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")

    rc, data = _doctor_json(root, "--repo")

    check = data["checks"]["repo_readiness"]
    assert check["status"] == "not_run", check
    assert SDETKIT_INTERNAL in check["summary"]
    assert check["evidence"] == [] and check["fix"] == []
    assert "repo_readiness" not in [item["id"] for item in data["next_actions"]]
    assert rc == 0


def test_doctor_repo_still_checks_sdetkit_s_own_repository(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", "sdetkit")

    _rc, data = _doctor_json(root, "--repo")

    check = data["checks"]["repo_readiness"]
    assert check["status"] == "fail"
    assert any("ci.sh" in item.get("path", "") for item in check["evidence"])


# pip check: it ran in SDETKit's own environment, whatever the project's was.
def _fake_pip(monkeypatch: pytest.MonkeyPatch, env: ProjectPython) -> list[list[str]]:
    seen: list[list[str]] = []

    def fake_run(cmd, *, cwd=None):
        seen.append(list(cmd))
        return 0, "", ""

    monkeypatch.setattr(doctor, "_run", fake_run)
    monkeypatch.setattr(doctor, "resolve_project_python", lambda root, explicit=None: env)
    return seen


def test_pip_check_runs_in_the_project_s_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project")
    seen = _fake_pip(monkeypatch, ProjectPython("/work/.venv/bin/python", ".venv"))

    check = doctor._deps_check(root)

    assert seen == [["/work/.venv/bin/python", "-m", "pip", "check"]]
    assert check["status"] == "pass"
    assert check["meta"]["python"] == "/work/.venv/bin/python"


def test_pip_check_does_not_run_without_the_project_s_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project", "calc_not_installed_anywhere")
    seen = _fake_pip(monkeypatch, ProjectPython(sys.executable, SDETKIT_SOURCE))

    check = doctor._deps_check(root)

    assert seen == []
    assert check["status"] == "not_run"
    assert "no environment of the project's own" in check["summary"]
    assert "python -m venv .venv" in check["summary"]


def test_pip_check_uses_sdetkit_s_interpreter_when_the_project_is_installed_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The project installed beside SDETKit in one environment: that environment is the project's.
    root = _project(tmp_path / "project", "pytest")
    seen = _fake_pip(monkeypatch, ProjectPython(sys.executable, SDETKIT_SOURCE))

    check = doctor._deps_check(root)

    assert seen and seen[0][0] in {sys.executable, doctor.shutil.which("uv")}
    assert check["status"] == "pass"


# maintenance: 27 workflow files only sdetkit's repository has (GHAS bots and the like).
def _maintenance(root: Path) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sdetkit",
            "maintenance",
            "--include-check",
            "github_automation_check",
            "--format",
            "json",
        ],
        cwd=root,
        env=clean_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    return json.loads(proc.stdout)


def test_maintenance_workflow_inventory_does_not_run_on_a_customer_project(tmp_path: Path) -> None:
    report = _maintenance(_project(tmp_path / "project"))

    check = report["checks"]["github_automation_check"]
    assert check["status"] == "not_run"
    assert check["ok"] is None
    assert SDETKIT_INTERNAL in check["summary"]
    assert report["ok"] is True
    assert report["recommendations"] == ["All maintenance checks passed."]


def test_maintenance_workflow_inventory_still_runs_on_sdetkit(tmp_path: Path) -> None:
    report = _maintenance(_project(tmp_path / "project", "sdetkit"))

    check = report["checks"]["github_automation_check"]
    assert check["status"] == "fail"
    assert check["ok"] is False
    assert report["ok"] is False


def test_a_report_with_a_check_that_did_not_run_is_rendered_as_not_run() -> None:
    report = {
        "ok": True,
        "score": 100,
        "checks": {"x": {"ok": None, "status": "not_run", "summary": "s", "details": {}}},
        "recommendations": [],
        "meta": {"mode": "quick"},
    }

    assert "- NOT RUN x: s" in maintenance_cli._render_text(report)
    assert "| x | NOT RUN | s |" in maintenance_cli._render_markdown(report)


# init's security.yml was one `echo`, and doctor --ci took any file named security.yml.
def _ci_project(root: Path, security_yml: str) -> Path:
    workflows = _project(root) / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for name in ("ci.yml", "quality.yml"):
        (workflows / name).write_text(
            (TEMPLATES / ".github" / "workflows" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    (workflows / "security.yml").write_text(security_yml, encoding="utf-8")
    return root


def test_a_workflow_named_security_yml_that_scans_nothing_is_not_a_security_check(
    tmp_path: Path,
) -> None:
    root = _ci_project(
        tmp_path / "project",
        "name: security\non: [push]\njobs:\n  s:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo 'Run your security checks here'\n",
    )

    _evidence, missing = doctor._check_ci_workflows(root)

    assert missing == ["security"]


def test_init_s_security_workflow_runs_a_scanner(tmp_path: Path) -> None:
    template = (TEMPLATES / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    root = _ci_project(tmp_path / "project", template)

    assert "echo" not in template
    assert "pip-audit" in build_repo_model(root).ci_security_tools()
    assert doctor._check_ci_workflows(root)[1] == []
