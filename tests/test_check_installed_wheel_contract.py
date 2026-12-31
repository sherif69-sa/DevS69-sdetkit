from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _script_path() -> Path:
    return (
        Path(__file__).resolve().parent.parent / "tests" / "contract" / "check_installed_wheel.py"
    )


def _load_module():
    script = _script_path()
    spec = importlib.util.spec_from_file_location("check_installed_wheel_contract", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_exposes_executable_command_line_entrypoint() -> None:
    proc = subprocess.run(
        [sys.executable, str(_script_path()), "--help"],
        text=True,
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0
    assert "Run installed-wheel CLI contract checks." in proc.stdout


def _fake_cli(calls: list[tuple[Path, tuple[str, ...]]]):
    """A stand-in for the installed CLI that answers every command main() runs as expected."""

    def fake_run(cli_python: Path, repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        calls.append((cli_python, args))
        command = [str(cli_python), "-m", "sdetkit", *args]

        if args[:2] == ("repo", "init"):
            src = _script_path().parents[2] / "src/sdetkit/templates/enterprise_python"
            shutil.copytree(
                src,
                repo_root,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__init__.py", "__pycache__"),
            )
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        if args[:2] == ("integration", "check"):
            payload = {
                "summary": {"failed": 0, "passed": True, "total": 0},
                "checks": [],
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

        if args[:2] == ("forensics", "bundle"):
            bundle_path = repo_root / "build" / "installed-wheel-bundle.zip"
            bundle_path.parent.mkdir(parents=True, exist_ok=True)
            import zipfile

            with zipfile.ZipFile(bundle_path, "w") as zf:
                zf.writestr("manifest.json", "{}")
                zf.writestr("run.json", "{}")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        if args[:1] == ("adoption-surface",):
            out_path = Path(args[args.index("--out") + 1])
            out_path.write_text(
                json.dumps(
                    {
                        "detected_languages": [{"name": "cpp"}, {"name": "python"}],
                        "authority_boundary": {
                            "automation_allowed": False,
                            "patch_application_allowed": False,
                            "merge_authorized": False,
                            "semantic_equivalence_proven": False,
                        },
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        if args[:2] == ("security", "scan"):
            sarif_path = Path(args[args.index("--output") + 1])
            sbom_path = Path(args[args.index("--sbom-output") + 1])
            sarif_path.write_text("{}\n", encoding="utf-8")
            sbom_path.write_text("{}\n", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        if args[:2] == ("investigate", "failure"):
            payload = {
                "classification": "PYTEST_ASSERTION_FAILURE",
                "automation_allowed": False,
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

        payload = {}
        if args[:2] == ("kits", "list"):
            payload = {
                "kits": [
                    {"slug": slug}
                    for slug in ["forensics", "integration", "release", "intelligence"]
                ]
            }
        elif args[:3] == ("intelligence", "flake", "classify"):
            payload = {
                "summary": {"flaky": 1, "stable_failing": 0, "stable_passing": 1},
                "tests": [{"fingerprint": "fp-1"}],
            }
        elif args[:2] == ("forensics", "compare"):
            payload = {"regression_summary": {"changed_failures": 1, "new_failures": 1}}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

    return fake_run


def _fake_python(calls: list[tuple[Path, tuple[str, ...]]], *, returncode: int, stdout: str):
    def fake_run_python(cli_python: Path, cwd: Path, code: str) -> subprocess.CompletedProcess[str]:
        calls.append((cli_python, ("-c", code)))
        stderr = "" if returncode == 0 else "FileNotFoundError: public_command_surface.json"
        return subprocess.CompletedProcess(
            [str(cli_python), "-c", code], returncode, stdout=stdout, stderr=stderr
        )

    return fake_run_python


def test_main_preserves_virtualenv_python_path(tmp_path: Path, monkeypatch) -> None:
    module = _load_module()
    requested_python = Path(".venv-smoke/bin/python")
    expected_python = Path(os.path.abspath(requested_python))
    calls: list[tuple[Path, tuple[str, ...]]] = []
    monkeypatch.setattr(module, "_run", _fake_cli(calls))
    monkeypatch.setattr(module, "_run_python", _fake_python(calls, returncode=0, stdout="dict\n"))

    rc = module.main(["--python", str(requested_python), "--repo-root", str(tmp_path)])

    assert rc == 0
    assert calls
    assert ("-c", module.PACKAGE_DATA_PROBE) in [args for _, args in calls]
    assert all(cli_python == expected_python for cli_python, _ in calls)
    assert expected_python != Path(sys.executable).resolve()


def test_main_fails_when_the_wheel_lacks_the_command_surface_contract(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    module = _load_module()
    calls: list[tuple[Path, tuple[str, ...]]] = []
    monkeypatch.setattr(module, "_run", _fake_cli(calls))
    monkeypatch.setattr(module, "_run_python", _fake_python(calls, returncode=1, stdout=""))

    rc = module.main(["--python", ".venv-smoke/bin/python", "--repo-root", str(tmp_path)])

    assert rc == 1
    assert "does not ship sdetkit/public_command_surface.json" in capsys.readouterr().err


def _fake_package(root: Path, *, with_contract: bool) -> Path:
    package = root / "sdetkit"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    if with_contract:
        (package / "public_command_surface.json").write_text('{"commands": []}\n', encoding="utf-8")
    return root


def test_package_data_probe_reads_the_contract_from_the_package(tmp_path: Path) -> None:
    module = _load_module()
    root = _fake_package(tmp_path, with_contract=True)
    code = f"import sys\nsys.path.insert(0, {str(root)!r})\n" + module.PACKAGE_DATA_PROBE
    proc = module._run_python(Path(sys.executable), root, code)

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "dict"


def test_package_data_probe_fails_when_the_package_lacks_the_contract(tmp_path: Path) -> None:
    module = _load_module()
    root = _fake_package(tmp_path, with_contract=False)
    code = f"import sys\nsys.path.insert(0, {str(root)!r})\n" + module.PACKAGE_DATA_PROBE
    proc = module._run_python(Path(sys.executable), root, code)

    assert proc.returncode != 0
    assert "public_command_surface.json" in proc.stderr


def test_run_clears_ci_environment_for_local_smoke(tmp_path: Path, monkeypatch) -> None:
    module = _load_module()
    monkeypatch.setenv("CI", "true")

    captured: dict[str, str | None] = {}

    def fake_subprocess_run(*args, **kwargs):
        assert "-I" in args[0]
        env = kwargs.get("env", {})
        captured["CI"] = env.get("CI")
        return subprocess.CompletedProcess(args[0], 0, stdout="{}", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_subprocess_run)

    module._run(Path(".venv-smoke/bin/python"), tmp_path, "kits", "list", "--format", "json")

    assert captured["CI"] is None


@pytest.mark.parametrize("damage", ["removed", "changed", "empty"])
def test_incomplete_preset_fails_even_when_cli_exits_zero(
    tmp_path: Path, monkeypatch, capsys, damage: str
) -> None:
    module = _load_module()
    calls = []
    fake = _fake_cli(calls)

    def incomplete(cli_python, cwd, *args):
        result = fake(cli_python, cwd, *args)
        if args[:2] == ("repo", "init"):
            policy = cwd / ".github/workflows/security.yml"
            if damage == "removed":
                policy.unlink()
            else:
                policy.write_bytes(b"" if damage == "empty" else b"changed")
        return result

    monkeypatch.setattr(module, "_run", incomplete)
    monkeypatch.setattr(module, "_run_python", _fake_python(calls, returncode=0, stdout="dict\n"))
    assert module.main(["--python", "python", "--repo-root", str(tmp_path)]) == 1
    assert ".github/workflows/security.yml" in capsys.readouterr().err


def test_package_probe_cannot_import_from_pythonpath_or_working_directory(
    tmp_path: Path, monkeypatch
) -> None:
    module = _load_module()
    injected = tmp_path / "checkout"
    injected.mkdir()
    (injected / "checkout_marker.py").touch()
    (tmp_path / "cwd_marker.py").touch()
    monkeypatch.setenv("PYTHONPATH", str(injected))
    proc = module._run_python(
        Path(sys.executable),
        tmp_path,
        "from importlib.util import find_spec\n"
        "print(find_spec('checkout_marker') is None, find_spec('cwd_marker') is None)",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "True True"
