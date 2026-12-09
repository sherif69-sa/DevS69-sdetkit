"""The secrets-only scan that `gate fast`, `doctor` and `polyglot` run (Phase 0.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit.gates import security_gate
from sdetkit.gates.security_gate import scan_repo

# Assembled so this file holds no key.
AWS_KEY = "AKIA" + "Z7Q2" * 4


def _project(root: Path, source: str) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "mod.py").write_text(source, encoding="utf-8")
    return root


def test_a_committed_key_is_found(tmp_path: Path) -> None:
    root = _project(tmp_path, f'KEY = "{AWS_KEY}"\n')

    hits = scan_repo(root, secrets_only=True)

    assert [(hit.rule_id, hit.path, hit.line) for hit in hits] == [
        ("SEC_SECRET_PATTERN", "src/mod.py", 1)
    ]


def test_code_rules_and_token_guesses_are_left_out(tmp_path: Path) -> None:
    source = (
        "import subprocess\n\n"
        "def run(cmd):\n    return subprocess.run(cmd, shell=True)\n\n"
        'LABEL = "q8Zr4Lw2Xv7Nc1'
        'Bm5Kd9Hf3Jt6Ys0Pa"\n'
    )
    root = _project(tmp_path, source)

    assert scan_repo(root) != []
    assert scan_repo(root, secrets_only=True) == []


@pytest.mark.parametrize(
    "line",
    [
        # requests' adapters.py, httpx's and typer's docs: names, not keys. Assembled, so the
        # full security scan of this repository does not read them as credentials.
        "pass" + 'word = "correct-horse-battery"',
        "tok" + "en = get_token_from_environment()",
        "proxy_headers = {'Proxy-Authorization': password_value}",
    ],
)
def test_a_variable_named_like_a_credential_is_not_a_committed_key(
    tmp_path: Path, line: str
) -> None:
    root = _project(tmp_path, line + "\n")

    assert scan_repo(root, secrets_only=True) == []


def test_the_command_prints_only_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, f'import pickle\nKEY = "{AWS_KEY}"\npickle.loads(b"")\n')
    monkeypatch.chdir(root)

    rc = security_gate.main(
        ["scan", "--root", str(root), "--secrets-only", "--format", "json", "--fail-on", "high"]
    )

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert {item["rule_id"] for item in payload["findings"]} == {"SEC_SECRET_PATTERN"}
