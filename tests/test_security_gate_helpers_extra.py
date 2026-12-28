from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import sdetkit.security_gate as sg
from sdetkit.lockfiles import PinnedPackage, pinned_python_packages


def _call(expr: str):
    node = ast.parse(expr).body[0]
    assert isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
    return node.value


def test_ast_helper_detectors() -> None:
    c1 = _call("open('/tmp/x', 'w')")
    assert sg._call_name(c1) == "open"
    assert sg._is_write_mode_open(c1)
    assert sg._is_absolute_literal(c1)

    c2 = _call("yaml.load(data, Loader=yaml.SafeLoader)")
    assert sg._is_safe_yaml_loader(c2)

    c3 = _call("requests.get(url)")
    assert sg._looks_untrusted_path_args(c3) is False


def test_misc_helper_functions() -> None:
    assert sg._looks_like_slug("very-long-token-with-many-segments")
    assert sg._looks_like_uuid("123e4567-e89b-12d3-a456-426614174000")
    assert sg._looks_like_hex_digest("a" * 64)
    assert sg._looks_like_path("src/app.py")
    assert sg._normalized_message("  hi  ") == "hi"
    fp = sg._fingerprint("R", "p", 1, "m")
    assert isinstance(fp, str) and fp


def test_security_gate_leaves_out_other_checkouts_inside_the_repository(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("print('x')\n", encoding="utf-8")
    worktree = tmp_path / ".claude" / "worktrees" / "bold"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: ../../../.git/worktrees/bold\n", encoding="utf-8")
    (worktree / "a.py").write_text("print('x')\n", encoding="utf-8")
    (tmp_path / ".gitmodules").write_text(
        '[submodule "lib"]\n\tpath = lib\n\turl = ../lib.git\n', encoding="utf-8"
    )
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / ".git").write_text("gitdir: ../.git/modules/lib\n", encoding="utf-8")
    (tmp_path / "lib" / "b.py").write_text("print('y')\n", encoding="utf-8")

    rels = [f.relative_to(tmp_path).as_posix() for f in sg._iter_files(tmp_path)]

    # Every text file is read for credentials (plan item 1.10), `.gitmodules` included.
    assert rels == [".gitmodules", "a.py", "lib/b.py"]


def test_security_gate_helper_paths_and_rendering(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("print('x')\n", encoding="utf-8")
    (src / "b.bin").write_bytes(b"\xff\xfe")
    (src / ".git").mkdir()
    (src / ".git" / "x.py").write_text("print(1)\n", encoding="utf-8")

    files = sg._iter_files(src)
    rels = [f.relative_to(src).as_posix() for f in files]
    assert "a.py" in rels
    assert ".git/x.py" not in rels
    assert sg._should_scan_file(src / "a.py") is True
    assert sg._should_scan_file(src / "b.bin") is False

    allow = tmp_path / "allow.json"
    allow.write_text(
        '{"entries":[{"rule_id":"SEC_OS_SYSTEM","path":"src/a.py","line":1}]}\n', encoding="utf-8"
    )
    entries = sg._load_repo_allowlist(allow)
    finding = sg.Finding("SEC_OS_SYSTEM", "error", "src/a.py", 1, 1, "m")
    assert sg._repo_allowed(entries, finding) is True
    assert sg._inline_allowed(["# sdetkit: allow-security SEC_OS_SYSTEM"], finding) is True

    allow.write_text('{"bad":1}\n', encoding="utf-8")
    with pytest.raises(KeyError):
        sg._load_repo_allowlist(allow)

    secret_line = "api_" + "key=ABCDEFGH\n"
    findings = sg._scan_text_patterns("src/a.py", secret_line)
    assert any(x.rule_id == "SEC_SECRET_PATTERN" for x in findings)
    findings.append(
        sg.Finding(
            rule_id="SEC_DEBUG_PRINT",
            severity="info",
            path="src/a.py",
            line=2,
            column=1,
            message="debug print",
            suggestion="",
            fingerprint="fp-debug",
        )
    )

    payload = sg._to_json_payload(findings)
    assert "findings" in payload and "counts" in payload
    assert "findings:" in sg._to_text(findings, sbom_components=2).lower()
    sarif = sg._to_sarif(findings)
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "sdetkit-security-gate"
    assert any(result["level"] == "note" for result in sarif["runs"][0]["results"])
    rendered_sarif = json.loads(sg._render(findings, "sarif", include_info=False))
    assert all(result["level"] != "note" for result in rendered_sarif["runs"][0]["results"])

    assert sg._severity_trips(findings, "warn") is True
    assert sg._severity_trips([], "error") is False

    budgets = sg._parse_rule_budgets(["SEC_OS_SYSTEM=1", "SEC_WEAK_HASH=2"])
    assert budgets["SEC_OS_SYSTEM"] == 1
    with pytest.raises(sg.SecurityScanError):
        sg._parse_rule_budgets(["badbudget"])

    budget_payload, ok = sg._enforce_budgets(
        [finding],
        max_total=None,
        max_info=None,
        max_warn=None,
        max_error=None,
        rule_budgets={"SEC_OS_SYSTEM": 0},
    )
    assert ok is False
    assert budget_payload["rule_limits"]["SEC_OS_SYSTEM"] == 0
    assert budget_payload["exceeded_rules"][0]["count"] == 1

    base_entries = sg._make_baseline_entries([finding])
    assert base_entries and base_entries[0]["rule_id"] == "SEC_OS_SYSTEM"
    assert sg._filter_new([finding], base_entries) == []

    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps({"entries": base_entries}), encoding="utf-8")
    assert sg._load_baseline(baseline_path) == base_entries

    scan_path = tmp_path / "scan.json"
    scan_payload = {
        "findings": [
            {
                "rule_id": "SEC_OS_SYSTEM",
                "severity": "error",
                "path": "x.py",
                "line": "1",
                "column": "2",
                "message": "m",
                "suggestion": "s",
                "fingerprint": "fp",
            },
            {"rule_id": "BAD", "severity": "x"},
        ],
        "sbom": {"components": []},
    }
    scan_path.write_text(json.dumps(scan_payload), encoding="utf-8")
    loaded, sbom = sg._load_scan_json(scan_path)
    assert len(loaded) == 1
    assert sbom == {"components": []}

    rendered = sg._render(loaded, "json", new_only=[], sbom=sbom)
    assert '"new_findings"' in rendered
    assert "sbom components" in sg._render(loaded, "text", new_only=loaded, sbom=sbom).lower()


def test_inject_requests_timeout_skips_invalid_ast_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "requests.get(url)\n"
    tree = ast.parse(text)
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call))
    call.end_col_offset = -1

    monkeypatch.setattr(sg.ast, "parse", lambda _text: tree)

    injected = sg._inject_requests_timeout(text, 9)
    assert injected == text


def test_security_gate_fix_and_dep_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    req = tmp_path / "requirements.txt"
    req.write_text("filelock==3.18.0\npyyaml==5.4\n", encoding="utf-8")

    parsed = pinned_python_packages(tmp_path)
    assert PinnedPackage("requirements.txt", 1, "filelock", "3.18.0") in parsed
    vulns = sg._scan_dependency_vulns_offline(tmp_path)
    assert vulns and all(v.rule_id == "SEC_DEP_VULN" for v in vulns)

    sbom = sg._generate_sbom_cyclonedx(tmp_path)
    assert sbom["bomFormat"] == "CycloneDX"

    py = tmp_path / "x.py"
    py.write_text("import yaml\na = yaml.load(x)\n", encoding="utf-8")
    assert sg._fix_yaml_safe_load(py) is True
    assert "safe_load" in py.read_text(encoding="utf-8")

    injected = sg._inject_requests_timeout("requests.get(url)\nrequests.post(url, timeout=1)\n", 7)
    assert "requests.get(url, timeout=7)" in injected

    py2 = tmp_path / "y.py"
    py2.write_text("import requests\nrequests.get(url)\n", encoding="utf-8")
    assert sg._fix_requests_timeout(py2, 5) is True
    assert "timeout=5" in py2.read_text(encoding="utf-8")

    monkeypatch.setattr(sg.shutil, "which", lambda _x: None)
    ok, msg = sg._run_ruff_fix(tmp_path)
    assert ok is False
    assert "not available" in msg


def test_security_gate_iter_files_skips_generated_dirs(tmp_path: Path) -> None:
    (tmp_path / ".nox" / "session").mkdir(parents=True)
    (tmp_path / ".nox" / "session" / "bad.py").write_text(
        "import os\nos.system('x')\n", encoding="utf-8"
    )
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "activate.py").write_text(
        "import os\nos.system('x')\n", encoding="utf-8"
    )
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "generated.py").write_text("import os\nos.system('x')\n", encoding="utf-8")
    (tmp_path / "docs" / "artifacts" / "run").mkdir(parents=True)
    (tmp_path / "docs" / "artifacts" / "run" / "generated.json").write_text(
        '{"token":"abc123"}\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "good.py").write_text("print('ok')\n", encoding="utf-8")

    files = [p.relative_to(tmp_path).as_posix() for p in sg._iter_files(tmp_path)]

    assert "src/good.py" in files
    assert all(not item.startswith(".nox/") for item in files)
    assert all(not item.startswith(".venv/") for item in files)
    assert all(not item.startswith("site/") for item in files)
    assert all(not item.startswith("docs/artifacts/") for item in files)


def test_security_gate_allows_debug_print_in_allowlisted_src_modules(tmp_path: Path) -> None:
    module = tmp_path / "src" / "sdetkit" / "onboarding.py"
    module.parent.mkdir(parents=True)
    module.write_text("print('debug')\n", encoding="utf-8")

    findings = sg.scan_repo(tmp_path)

    assert not any(f.rule_id == "SEC_DEBUG_PRINT" for f in findings)


def test_security_gate_flags_debug_print_outside_allowlisted_src_modules(tmp_path: Path) -> None:
    module = tmp_path / "src" / "sdetkit" / "non_allowlisted_module.py"
    module.parent.mkdir(parents=True)
    module.write_text("print('debug')\n", encoding="utf-8")

    findings = sg.scan_repo(tmp_path)

    assert any(f.rule_id == "SEC_DEBUG_PRINT" for f in findings)


def test_security_gate_allows_debug_print_in_modules(tmp_path: Path) -> None:
    module = tmp_path / "src" / "sdetkit" / "alpha_99.py"
    module.parent.mkdir(parents=True)
    module.write_text("print('debug')\n", encoding="utf-8")

    findings = sg.scan_repo(tmp_path)

    assert not any(f.rule_id == "SEC_DEBUG_PRINT" for f in findings)


def test_security_gate_allows_debug_print_in_readiness_and_evidence_modules(
    tmp_path: Path,
) -> None:
    readiness_module = tmp_path / "src" / "sdetkit" / "readiness" / "custom_readiness.py"
    readiness_module.parent.mkdir(parents=True)
    readiness_module.write_text("print('debug')\n", encoding="utf-8")
    evidence_module = tmp_path / "src" / "sdetkit" / "evidence" / "custom_evidence.py"
    evidence_module.parent.mkdir(parents=True)
    evidence_module.write_text("print('debug')\n", encoding="utf-8")

    findings = sg.scan_repo(tmp_path)

    assert not any(f.rule_id == "SEC_DEBUG_PRINT" for f in findings)


def test_inject_requests_timeout_keeps_multiline_trailing_comma_calls_valid() -> None:
    text = "import requests\n\nrequests.get(\n    url,\n    headers=h,\n)\n"
    out = sg._inject_requests_timeout(text, 10)
    ast.parse(out)
    assert out == "import requests\n\nrequests.get(\n    url,\n    headers=h, timeout=10,\n)\n"


def test_inject_requests_timeout_targets_the_right_call_after_non_ascii_text() -> None:
    text = 'foo("é", requests.get(url))\n'
    out = sg._inject_requests_timeout(text, 10)
    assert out == 'foo("é", requests.get(url, timeout=10))\n'


def test_inject_requests_timeout_handles_a_call_without_arguments() -> None:
    assert sg._inject_requests_timeout("requests.get()\n", 3) == "requests.get(timeout=3)\n"


@pytest.mark.parametrize(
    ("call", "fixed"),
    [
        (
            "subprocess.run(['git', 'status'], shell=True)",
            "subprocess.run(['git', 'status'], shell=False)",
        ),
        (
            "subprocess.check_output(('ls', path), shell=True, text=True)",
            "subprocess.check_output(('ls', path), shell=False, text=True)",
        ),
        (
            "subprocess.Popen(args=['make', 'test'], shell = True)",
            "subprocess.Popen(args=['make', 'test'], shell = False)",
        ),
        (
            "subprocess.run(\n    ['/usr/bin/env', 'python3', '-V'],\n    shell=True,\n)",
            "subprocess.run(\n    ['/usr/bin/env', 'python3', '-V'],\n    shell=False,\n)",
        ),
        (
            "x = 'é'; subprocess.call(['tool.exe', '-v'], shell=True)",
            "x = 'é'; subprocess.call(['tool.exe', '-v'], shell=False)",
        ),
    ],
)
def test_shell_rewrite_turns_the_shell_off_for_a_list_that_starts_with_a_program(
    call: str, fixed: str
) -> None:
    out, left = sg._rewrite_subprocess_shell(f"import subprocess\n{call}\n")

    assert out == f"import subprocess\n{fixed}\n"
    assert left == []


@pytest.mark.parametrize(
    "call",
    [
        # The shell splits a string, expands variables and runs pipes: without it, the whole
        # string is the name of a program, and the call breaks.
        "subprocess.run('echo hi', shell=True)",
        "subprocess.run(f'ls {path}', shell=True)",
        # Built at run time: nothing shows what it holds.
        "subprocess.run(cmd, shell=True)",
        "subprocess.run([prog, '-v'], shell=True)",
        "subprocess.run([*cmd], shell=True)",
        "subprocess.run([], shell=True)",
        # A list whose first item is still shell code.
        "subprocess.run(['ls -la'], shell=True)",
        "subprocess.run(['echo $HOME'], shell=True)",
        "subprocess.run(['~/bin/tool'], shell=True)",
        "subprocess.run(['FOO=1'], shell=True)",
        "subprocess.run(['a|b'], shell=True)",
        # `executable` names the shell while the shell is on, and the program once it is off.
        "subprocess.run(['build'], shell=True, executable='/bin/bash')",
    ],
)
def test_shell_rewrite_leaves_a_command_that_needs_the_shell_to_a_person(call: str) -> None:
    text = f"import subprocess\n{call}\n"

    out, left = sg._rewrite_subprocess_shell(text)

    assert out == text
    assert left == [2]


def test_shell_rewrite_changes_only_the_calls_the_scan_flags() -> None:
    text = (
        "import subprocess\n"
        "# shell=True in a comment stays\n"
        "NOTE = 'subprocess.run(x, shell=True)'\n"
        "helper(['git', 'status'], use_shell=True)\n"
        "run(['git', 'status'], shell=True)\n"
        "subprocess.run(['git'], shell=False)\n"
    )

    assert sg._rewrite_subprocess_shell(text) == (text, [])


def test_shell_rewrite_leaves_an_allowed_call_alone() -> None:
    text = (
        "import subprocess\n"
        "# sdetkit: allow-security SEC_SUBPROCESS_SHELL_TRUE\n"
        "subprocess.run(['npm', 'test'], shell=True)\n"
        "subprocess.run('make', shell=True)  # sdetkit: allow-security SEC_SUBPROCESS_SHELL_TRUE\n"
    )

    assert sg._rewrite_subprocess_shell(text) == (text, [])


def test_shell_rewrite_leaves_a_file_that_does_not_parse() -> None:
    text = "import subprocess\nsubprocess.run(['git'], shell=True\n"

    assert sg._rewrite_subprocess_shell(text) == (text, [])


def test_shell_rewrite_reads_a_subprocess_call_that_a_method_call_follows() -> None:
    # `.check_returncode()` and `.decode()` start where the subprocess call starts: the call
    # after it is not the one the scan reports, and has no `shell` of its own.
    text = (
        "import subprocess\n"
        "subprocess.run(['git', 'status'], shell=True).check_returncode()\n"
        "out = subprocess.check_output('ls -l', shell=True).decode()\n"
        "subprocess.Popen(['make'], shell=True).communicate(timeout=5)\n"
    )

    out, left = sg._rewrite_subprocess_shell(text)

    assert out == (
        "import subprocess\n"
        "subprocess.run(['git', 'status'], shell=False).check_returncode()\n"
        "out = subprocess.check_output('ls -l', shell=True).decode()\n"
        "subprocess.Popen(['make'], shell=False).communicate(timeout=5)\n"
    )
    assert left == [3]


def test_yaml_safe_load_rewrite_leaves_calls_with_a_loader_alone() -> None:
    text = (
        "import yaml\n"
        "a = yaml.load(f)\n"
        "b = yaml.load(f, Loader=yaml.SafeLoader)\n"
        "c = yaml.load(f, yaml.FullLoader)\n"
    )
    out = sg._rewrite_yaml_safe_load(text)
    assert out == (
        "import yaml\n"
        "a = yaml.safe_load(f)\n"
        "b = yaml.load(f, Loader=yaml.SafeLoader)\n"
        "c = yaml.load(f, yaml.FullLoader)\n"
    )


@pytest.mark.parametrize(
    ("pin", "flagged"),
    [
        # CVE-2020-14343 affects PyYAML before 5.4; 5.4 is the fix.
        ("pyyaml==5.3", True),
        ("pyyaml==5.3.1", True),
        ("pyyaml==5.4", False),
        ("pyyaml==5.4.1", False),
        # CVE-2019-10906 affects Jinja2 before 2.10.1.
        ("jinja2==2.10", True),
        ("jinja2==2.10.0", True),
        ("jinja2==2.10.1", False),
        ("jinja2==2.10.3", False),
    ],
)
def test_the_offline_vulnerability_rules_match_exact_versions(
    tmp_path: Path, pin: str, flagged: bool
) -> None:
    # Before, a version was matched by prefix: the fixed pyyaml 5.4 and jinja2 2.10.1 read as
    # vulnerable.
    (tmp_path / "requirements.txt").write_text(pin + "\n", encoding="utf-8")

    vulns = sg._scan_dependency_vulns_offline(tmp_path)

    assert bool(vulns) is flagged, [v.message for v in vulns]
