"""`security scan` reads JavaScript and TypeScript code, not only Python.

The rules are the Python ones, under the same ids: `eval()` and `new Function()` are
`SEC_DANGEROUS_EVAL`; `child_process.exec`/`execSync` (always a shell) and `spawn`/`execFile`
with `shell: true` are `SEC_SUBPROCESS_SHELL_TRUE`. Comments and strings are masked first, and
`exec` counts only when it comes from `child_process`, so `RegExp.prototype.exec` is not read
as a shell.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit.gates.security_gate import scan_repo


def _rules(tmp_path: Path, name: str, source: str) -> list[tuple[str, int]]:
    target = tmp_path / "src" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return [(f.rule_id, f.line) for f in scan_repo(tmp_path) if f.rule_id.startswith("SEC_")
            and f.rule_id in ("SEC_DANGEROUS_EVAL", "SEC_SUBPROCESS_SHELL_TRUE")]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("a.js", "const x = 1;\nconst y = eval(input);\n", [("SEC_DANGEROUS_EVAL", 2)]),
        ("a.ts", "const f = new Function('a', body);\n", [("SEC_DANGEROUS_EVAL", 1)]),
        (
            "run.js",
            "const { exec } = require('child_process');\n\nexec(`git log ${ref}`);\n",
            [("SEC_SUBPROCESS_SHELL_TRUE", 3)],
        ),
        (
            "run.mjs",
            "import cp from 'node:child_process';\ncp.execSync(command);\n",
            [("SEC_SUBPROCESS_SHELL_TRUE", 2)],
        ),
        (
            "run.ts",
            "import * as cp from 'child_process';\n"
            "cp.spawn(cmd, args, { stdio: 'inherit', shell: true });\n",
            [("SEC_SUBPROCESS_SHELL_TRUE", 2)],
        ),
        (
            "alias.cjs",
            "const { exec: run } = require('child_process');\nrun(cmd);\n",
            [("SEC_SUBPROCESS_SHELL_TRUE", 2)],
        ),
    ],
)
def test_dangerous_javascript_calls_are_found(
    tmp_path: Path, name: str, source: str, expected: list[tuple[str, int]]
) -> None:
    assert _rules(tmp_path, name, source) == expected


@pytest.mark.parametrize(
    "source",
    [
        # RegExp.prototype.exec is not a shell.
        "const m = /(\\d+)/.exec(text);\nconst n = pattern.exec(line);\n",
        # In comments and strings.
        "// never call eval(x) here\nconst msg = 'eval(x) is unsafe';\n/* new Function(a) */\n",
        # spawn and execFile take an argument list and run no shell by default.
        "const { spawn, execFile } = require('child_process');\n"
        "spawn('git', ['log']);\nexecFile('ls', ['-l'], cb);\n",
        # A method named eval, and an exec that is not child_process's.
        "page.eval(script);\nconst exec = makeRunner();\nexec(task);\n",
        # shell: false is the default made explicit.
        "const cp = require('child_process');\ncp.spawn(cmd, args, { shell: false });\n",
    ],
)
def test_safe_javascript_is_not_flagged(tmp_path: Path, source: str) -> None:
    assert _rules(tmp_path, "safe.js", source) == []


def test_python_files_keep_their_own_rules(tmp_path: Path) -> None:
    assert _rules(tmp_path, "a.py", "import subprocess\nsubprocess.run(c, shell=True)\n") == [
        ("SEC_SUBPROCESS_SHELL_TRUE", 2)
    ]


def test_the_secrets_only_scan_reads_no_code_rules(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("eval(x);\n", encoding="utf-8")

    assert scan_repo(tmp_path, secrets_only=True) == []
