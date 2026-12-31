from __future__ import annotations

from sdetkit import doctor


def stub_enterprise_env(monkeypatch, *, clean_tree_ok: bool = True) -> None:
    monkeypatch.setattr(doctor, "find_stdlib_shadowing", lambda _root: [])
    monkeypatch.setattr(doctor, "_in_virtualenv", lambda: True)
    monkeypatch.setattr(doctor, "_check_tools", lambda: (["git", "python3"], []))
    monkeypatch.setattr(doctor, "_check_pyproject_toml", lambda _root: (True, "ok"))
    monkeypatch.setattr(doctor, "_check_release_meta", lambda _root: (True, "ok", [], [], {}))
    monkeypatch.setattr(doctor, "_scan_non_ascii", lambda _root: ([], []))
    monkeypatch.setattr(doctor, "_check_ci_workflows", lambda _root: ([], []))
    monkeypatch.setattr(doctor, "_check_security_files", lambda _root: ([], []))
    monkeypatch.setattr(doctor, "_check_pre_commit", lambda _root: True)

    # Exercise the dependency check with the sample project's interpreter,
    # independently of the environment running the outer pytest session.
    def project_python(root):
        return str(root / ".venv" / "bin" / "python")

    monkeypatch.setattr(doctor, "_project_interpreter", project_python)
    monkeypatch.setattr(doctor, "_check_deps", lambda root, python: python == project_python(root))
    monkeypatch.setattr(doctor, "_check_clean_tree", lambda _root: clean_tree_ok)
    monkeypatch.setattr(doctor, "_check_repo_readiness", lambda _root: ([], []))
    monkeypatch.setattr(
        doctor,
        "_check_upgrade_audit",
        lambda _root, **_kwargs: (
            True,
            "ok",
            [],
            [],
            {"packages_audited": 0, "actionable_packages": 0},
        ),
    )
