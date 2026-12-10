"""`security scan` finds a shell command built in Go, Rust and Java, as `SEC_SUBPROCESS_SHELL_TRUE`.

The rule Python's `shell=True` and JavaScript's `child_process.exec` have, for the languages that
start a process with an argument list: a shell (`sh`, `bash`, `cmd`, `powershell` ...) given a
command string to run (`-c`, `/c`, `-Command`) runs whatever that string holds.

- Go: `exec.Command("sh", "-c", cmd)` and `exec.CommandContext(ctx, "bash", "-c", cmd)`.
- Rust: `Command::new("sh").arg("-c")` and `.args(["-c", cmd])`, in one statement.
- Java: `new ProcessBuilder("sh", "-c", cmd)`, `List.of("bash", "-c", ...)` given to it, and
  `Runtime.getRuntime().exec(new String[] {"sh", "-c", cmd})`.

An argument list without a shell, a shell run on a script file, and text in strings or comments
are not findings.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit.gates.security_gate import scan_repo


def _shell(tmp_path: Path, name: str, source: str) -> list[int]:
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return [f.line for f in scan_repo(tmp_path) if f.rule_id == "SEC_SUBPROCESS_SHELL_TRUE"]


@pytest.mark.parametrize(
    ("name", "source", "lines"),
    [
        ("run.go", 'package run\n\nimport "os/exec"\n\nfunc Run(cmd string) error {\n'
                   '\treturn exec.Command("sh", "-c", cmd).Run()\n}\n', [6]),
        ("ctx.go", 'package run\n\nfunc Run(ctx context.Context, c string) {\n'
                   '\t_ = exec.CommandContext(ctx, "/bin/bash", "-c", c)\n}\n', [4]),
        ("win.go", 'package run\n\nfunc Run(c string) {\n\t_ = exec.Command("cmd", "/C", c)\n}\n', [4]),
        ("src/run.rs", 'use std::process::Command;\n\npub fn run(cmd: &str) {\n'
                       '    Command::new("sh")\n        .arg("-c")\n        .arg(cmd)\n        .status()\n        .unwrap();\n}\n', [4]),
        ("src/args.rs", 'pub fn run(c: &str) {\n    std::process::Command::new("bash").args(["-c", c]).spawn().unwrap();\n}\n', [2]),
        ("src/main/java/Run.java", 'class Run {\n    void run(String c) throws Exception {\n'
                                   '        new ProcessBuilder("sh", "-c", c).start();\n    }\n}\n', [3]),
        ("src/main/java/List.java", 'class L {\n    void run(String c) throws Exception {\n'
                                    '        new ProcessBuilder(List.of("bash", "-c", c)).start();\n    }\n}\n', [3]),
        ("src/main/java/Exec.java", 'class E {\n    void run(String c) throws Exception {\n'
                                    '        Runtime.getRuntime().exec(new String[] {"sh", "-c", c});\n    }\n}\n', [3]),
    ],
)  # fmt: skip
def test_a_shell_given_a_command_string_is_found(
    tmp_path: Path, name: str, source: str, lines: list[int]
) -> None:
    assert _shell(tmp_path, name, source) == lines


@pytest.mark.parametrize(
    ("name", "source"),
    [
        # An argument list, no shell.
        ("run.go", 'package run\n\nfunc Run() {\n\t_ = exec.Command("git", "log", "-c", "x")\n}\n'),
        # A shell on a script file: no command string.
        ("script.go", 'package run\n\nfunc Run() {\n\t_ = exec.Command("bash", "deploy.sh")\n}\n'),
        # In a string and a comment.
        ("doc.go", 'package run\n\n// exec.Command("sh", "-c", x) is unsafe\nvar s = `exec.Command("sh", "-c", x)`\n'),
        ("src/ok.rs", 'pub fn run() {\n    std::process::Command::new("cargo").arg("-c").status().unwrap();\n}\n'),
        ("src/two.rs", 'pub fn run() {\n    let a = Command::new("sh");\n    let b = vec!["-c"];\n}\n'),
        ("src/main/java/Ok.java", 'class Ok {\n    void run() throws Exception {\n'
                                  '        new ProcessBuilder("git", "status").start();\n    }\n}\n'),
        ("src/main/java/Doc.java", 'class D {\n    // new ProcessBuilder("sh", "-c", x)\n'
                                   '    String s = "new ProcessBuilder(\\"sh\\", \\"-c\\", x)";\n}\n'),
    ],
)  # fmt: skip
def test_a_command_without_a_shell_string_is_not_flagged(
    tmp_path: Path, name: str, source: str
) -> None:
    assert _shell(tmp_path, name, source) == []


def test_the_secrets_only_scan_reads_no_code_rules(tmp_path: Path) -> None:
    (tmp_path / "run.go").write_text(
        'package run\n\nvar _ = exec.Command("sh", "-c", x)\n', encoding="utf-8"
    )

    assert scan_repo(tmp_path, secrets_only=True) == []
