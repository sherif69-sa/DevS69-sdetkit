from __future__ import annotations

import json
import os
from pathlib import Path

import sdetkit.cli as cli


def _run(args: list[str]) -> int:
    return cli.main(["security", *args])


def test_security_scan_detects_multiple_rules(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text(
        """
import hashlib
import os
import pickle
import requests
import yaml

print('debug')
os.system('echo bad')
value = eval('1+1')
obj = pickle.loads(data)
cfg = yaml.load(doc)
h = hashlib.md5(b'x').hexdigest()
resp = requests.get('https://example.com')
""".strip()
        + "\n",
        encoding="utf-8",
    )

    rc = _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    rules = {item["rule_id"] for item in payload["findings"]}
    assert {
        "SEC_DEBUG_PRINT",
        "SEC_OS_SYSTEM",
        "SEC_DANGEROUS_EVAL",
        "SEC_INSECURE_DESERIALIZATION",
        "SEC_YAML_UNSAFE_LOAD",
        "SEC_WEAK_HASH",
        "SEC_NETWORK_TIMEOUT",
    }.issubset(rules)


def test_security_scan_ignores_print_in_cli_modules(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src" / "sdetkit"
    src.mkdir(parents=True)
    (src / "cli.py").write_text("print('user output')\n", encoding="utf-8")

    rc = _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["findings"] == []


def test_security_baseline_regression_only(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    file = src / "mod.py"
    file.write_text("import os\nos.system('echo x')\n", encoding="utf-8")

    baseline = tmp_path / "baseline.json"
    assert _run(["baseline", "--root", str(tmp_path), "--output", str(baseline)]) == 0

    # Existing finding should not fail with baseline
    assert (
        _run(["check", "--root", str(tmp_path), "--baseline", str(baseline), "--format", "json"])
        == 0
    )

    # New finding should fail regression gate
    file.write_text(
        "import os\nimport requests\nos.system('echo x')\nrequests.get('https://example.com')\n",
        encoding="utf-8",
    )
    assert (
        _run(["check", "--root", str(tmp_path), "--baseline", str(baseline), "--format", "json"])
        == 1
    )


def test_security_scan_output_is_deterministic(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "z.py").write_text("import os\nos.system('z')\n", encoding="utf-8")
    (src / "a.py").write_text("import os\nos.system('a')\n", encoding="utf-8")

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    first = capsys.readouterr().out
    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    second = capsys.readouterr().out
    assert first == second


def test_security_sarif_shape(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("import os\nos.system('x')\n", encoding="utf-8")

    rc = _run(["scan", "--root", str(tmp_path), "--format", "sarif", "--fail-on", "none"])
    assert rc == 0
    sarif = json.loads(capsys.readouterr().out)
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "sdetkit-security-gate"
    assert run["tool"]["driver"]["rules"]
    assert run["results"][0]["ruleId"]
    assert run["results"][0]["locations"]


def test_security_check_json_reports_empty_new_findings_when_baseline_matches(
    tmp_path: Path, capsys
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    target = src / "mod.py"
    target.write_text("import os\nos.system('echo x')\n", encoding="utf-8")

    baseline = tmp_path / "baseline.json"
    assert _run(["baseline", "--root", str(tmp_path), "--output", str(baseline)]) == 0
    capsys.readouterr()

    assert (
        _run(["check", "--root", str(tmp_path), "--baseline", str(baseline), "--format", "json"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"]
    assert payload["new_findings"] == []


def test_security_check_json_reports_only_regressions_in_new_findings(
    tmp_path: Path, capsys
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    target = src / "mod.py"
    target.write_text(
        "import os\nimport requests\nos.system('echo x')\n",
        encoding="utf-8",
    )

    baseline = tmp_path / "baseline.json"
    assert _run(["baseline", "--root", str(tmp_path), "--output", str(baseline)]) == 0
    capsys.readouterr()

    target.write_text(
        "import os\nimport requests\nos.system('echo x')\nrequests.get('https://example.com')\n",
        encoding="utf-8",
    )
    assert (
        _run(["check", "--root", str(tmp_path), "--baseline", str(baseline), "--format", "json"])
        == 1
    )
    payload = json.loads(capsys.readouterr().out)
    all_rules = {item["rule_id"] for item in payload["findings"]}
    new_rules = {item["rule_id"] for item in payload["new_findings"]}
    assert "SEC_OS_SYSTEM" in all_rules
    assert "SEC_OS_SYSTEM" not in new_rules
    assert new_rules == {"SEC_NETWORK_TIMEOUT"}


def test_security_scan_ignores_symlink_that_escapes_root(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()

    outside = tmp_path.parent / "outside_security_scan.py"
    outside.write_text("import os\nos.system('escaped')\n", encoding="utf-8")
    try:
        os.symlink(outside, src / "escaped_link.py")
        assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["findings"] == []
    finally:
        outside.unlink(missing_ok=True)


def test_security_scan_skips_broken_symlink_without_failing(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()

    os.symlink(tmp_path / "missing.py", src / "missing_link.py")
    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == []


def test_security_scan_detects_empty_except_and_uncontrolled_path_read(
    tmp_path: Path, capsys
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text(
        """
from flask import request

def read_user():
    user_path = request.args['path']
    return Path(user_path).read_text(encoding='utf-8')

try:
    read_user()
except Exception:
    pass
""".strip()
        + "\n",
        encoding="utf-8",
    )

    rc = _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    rules = {item["rule_id"] for item in payload["findings"]}
    assert "SEC_UNCONTROLLED_PATH_EXPRESSION" in rules
    assert "SEC_EMPTY_EXCEPT" in rules


def test_security_scan_ignores_uuid_and_hex_digests(tmp_path: Path, capsys) -> None:
    import hashlib
    import json
    import uuid

    src = tmp_path / "src"
    src.mkdir()

    u = f"urn:uuid:{uuid.UUID(int=123456789)}"
    h = hashlib.sha256(b"sdetkit").hexdigest()[:24]

    (src / "a.py").write_text(
        f'X = "{u}"\nY = "{h}"\nZ = "github-pack-example"\n',
        encoding="utf-8",
    )

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    findings = data.get("findings", [])
    assert not any(f.get("rule_id") == "SEC_HIGH_ENTROPY_STRING" for f in findings)


def test_security_scan_ignores_upper_snake_constant_names_but_detects_token(
    tmp_path: Path,
    capsys,
) -> None:
    # A quoted constant name, as in a lazy-import table, is a name, not a secret. sdetkit's own
    # front door flagged `"ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION"` in src/sdetkit/doctor.py.
    token = "".join(("AbCdEfGh", "IjKlMnOp", "QrStUvWx", "Yz012345"))
    mixed = "_".join(("Adaptive", "FAILURE", "bundle", "SCHEMA", "version"))
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text(
        "MOVED = {\n"
        '    "ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION": "doctor_base",\n'
        '    "ENTERPRISE_RERUN_FAILED_COMMAND": "doctor_base",\n'
        "}\n"
        f'KEY = "{token}"\n'
        f'MIXED = "{mixed}"\n',
        encoding="utf-8",
    )

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    payload = json.loads(capsys.readouterr().out)
    lines = sorted(
        item["line"] for item in payload["findings"] if item["rule_id"] == "SEC_HIGH_ENTROPY_STRING"
    )

    # The token is caught; a name in one case is not; a name in mixed case still reads as a token.
    assert lines == [5, 6]


def test_security_scan_ignores_structured_snake_case_identifier_but_detects_token(
    tmp_path: Path,
    capsys,
) -> None:
    token = "".join(("AbCdEfGh", "IjKlMnOp", "QrStUvWx", "Yz012345"))
    target = tmp_path / "config.json"
    target.write_text(
        f'{{\n  "lane": "alpha_component_publish_stage",\n  "TOPSECRET_SAMPLE": "{token}"\n}}\n',
        encoding="utf-8",
    )

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    payload = json.loads(capsys.readouterr().out)
    findings = [
        item for item in payload["findings"] if item["rule_id"] == "SEC_HIGH_ENTROPY_STRING"
    ]

    assert len(findings) == 1
    assert findings[0]["path"] == "config.json"
    assert findings[0]["line"] == 3


def test_security_baseline_requires_output(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("import os\nos.system('x')\n", encoding="utf-8")

    rc = _run(["baseline", "--root", str(tmp_path)])
    assert rc == 2
    assert "requires --output" in capsys.readouterr().err


def test_security_enforce_threshold_and_report_scan_json(tmp_path: Path, capsys) -> None:
    scan_json = tmp_path / "scan.json"
    payload = {
        "findings": [
            {
                "rule_id": "SEC_OS_SYSTEM",
                "severity": "error",
                "path": "a.py",
                "line": 1,
                "column": 1,
                "message": "m",
                "fingerprint": "fp",
            }
        ],
        "sbom": {"components": [{"name": "x"}]},
    }
    scan_json.write_text(json.dumps(payload), encoding="utf-8")

    rc = _run(
        [
            "enforce",
            "--scan-json",
            str(scan_json),
            "--max-total",
            "0",
            "--format",
            "json",
        ]
    )
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False

    rc = _run(["enforce", "--scan-json", str(scan_json), "--max-total", "-1"])
    assert rc == 2

    sbom_out = tmp_path / "sbom.json"
    rc = _run(
        [
            "report",
            "--scan-json",
            str(scan_json),
            "--format",
            "json",
            "--sbom-output",
            str(sbom_out),
        ]
    )
    assert rc == 0
    assert sbom_out.exists()


def test_security_fix_apply_and_run_ruff_paths(tmp_path: Path, monkeypatch, capsys) -> None:
    src = tmp_path / "src"
    src.mkdir()
    target = src / "mod.py"
    target.write_text(
        "import subprocess\nimport yaml\nyaml.load(x)\nimport requests\nrequests.get(url)\n"
        "subprocess.run(['git', 'status'], shell=True)\n",
        encoding="utf-8",
    )

    monkeypatch.setattr("sdetkit.security_gate._run_ruff_fix", lambda _root: (True, "ruff fixed"))

    rc = _run(["fix", "--root", str(tmp_path), "--apply", "--run-ruff", "--timeout", "3"])
    assert rc == 0
    out = capsys.readouterr().out.lower()
    assert "ruff-fix applied" in out
    assert "files changed" in out
    txt = target.read_text(encoding="utf-8")
    assert "safe_load" in txt
    assert "timeout=3" in txt
    assert "shell=False" in txt


def test_security_fix_dry_run_with_run_ruff_writes_nothing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    target = tmp_path / "mod.py"
    target.write_text("import os, sys\n", encoding="utf-8")
    ran: list[Path] = []
    monkeypatch.setattr(
        "sdetkit.security_gate._run_ruff_fix", lambda root: (ran.append(root), (True, ""))[1]
    )

    assert _run(["fix", "--root", str(tmp_path), "--run-ruff"]) == 0

    assert ran == []  # `ruff check --fix` writes files: only --apply runs it
    assert "--apply" in capsys.readouterr().out
    assert target.read_text(encoding="utf-8") == "import os, sys\n"


def test_security_scan_ignores_boolean_policy_assignment_but_detects_token(
    tmp_path: Path,
    capsys,
) -> None:
    token = "".join(("AbCdEfGh", "IjKlMnOp", "QrStUvWx", "Yz012345"))
    policy_name = "_".join(("publication", "authorized"))
    policy_literal = f"{policy_name}=false"
    target = tmp_path / "policy.txt"
    target.write_text(
        f'policy = "{policy_literal}"\nsecret = "{token}"\n',
        encoding="utf-8",
    )

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    payload = json.loads(capsys.readouterr().out)
    findings = [
        item for item in payload["findings"] if item["rule_id"] == "SEC_HIGH_ENTROPY_STRING"
    ]

    assert len(findings) == 1
    assert findings[0]["path"] == "policy.txt"
    assert findings[0]["line"] == 2


def test_security_scan_ignores_word_assignment_but_detects_token_assignment(
    tmp_path: Path,
    capsys,
) -> None:
    token = "".join(("AbCdEfGh", "IjKlMnOp", "QrStUvWx", "Yz012345"))
    readable = "=".join(("latest_decision", "NOT_RUN"))
    secret = "=".join(("api_key", token))
    target = tmp_path / "report.txt"
    target.write_text(f'line = "{readable}"\nkey = "{secret}"\n', encoding="utf-8")

    assert _run(["scan", "--root", str(tmp_path), "--format", "json", "--fail-on", "none"]) == 0
    payload = json.loads(capsys.readouterr().out)
    findings = [
        item for item in payload["findings"] if item["rule_id"] == "SEC_HIGH_ENTROPY_STRING"
    ]

    assert [(item["path"], item["line"]) for item in findings] == [("report.txt", 2)]
