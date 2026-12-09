"""One secret scanner, in every text file (PRODUCT_PLAN.md 1.10 and 2.5).

The security gate and `repo check` had two pattern lists for the same credentials, and the gate
read only 11 file extensions, so an AWS key in a `.js` file was not found. The gate's private
key pattern (`BEGIN RSA KEY`) never matched a real RSA, EC or OpenSSH key. Now one catalogue of
fixed-shape credentials serves both, in every text file the gate walks.

The planted credentials are assembled at run time, so this file holds none itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit import repo_scan
from sdetkit.gates import security_gate

AWS_KEY = "AKIA" + "Q7XK2MPL4ZRW9TBN"


def _join(*pieces: str) -> str:
    # Pieces short enough that no line here reads as a high-entropy token to `repo check`.
    return "".join(pieces)


SAMPLES = {
    "Potential AWS access key": f'aws_key = "{AWS_KEY}"',
    "Potential AWS secret key": "aws_secret_access_key = "
    + _join("wJalrXUtnF", "EMIK7MDENG", "bPxRfiCY9k", "3QzT1vB2nX"),
    "Potential GitHub token": "token: "
    + _join("ghp_", "a1B2c3D4e5", "F6g7H8i9J0", "k1L2m3N4o5", "P6q7R8"),
    "Potential GitHub fine-grained token": "GH="
    + _join("github_pat_", "11ABCDEFG0", "aBcDeFgHiJ", "kL_mNoPqRs", "TuVwXyZ012", "3456789abc"),
    "Potential PEM private key (RSA)": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "Potential PEM private key (EC)": "-----BEGIN " + "EC PRIVATE KEY-----",
    "Potential PEM private key (OpenSSH)": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "Potential PEM private key (PKCS8)": "-----BEGIN " + "PRIVATE KEY-----",
}
# Source and config files of other languages: none of these was read before.
FILES = (
    "web/app.js",
    "web/main.ts",
    "web/view.tsx",
    "svc/main.go",
    "svc/Main.java",
    "svc/App.kt",
    "svc/lib.rs",
    "svc/Program.cs",
    "svc/app.rb",
    "svc/index.php",
    "infra/main.tf",
    "conf/app.properties",
    "conf/values.xml",
    "scripts/deploy.ps1",
    "Dockerfile",
)


def _message(label: str) -> str:
    return label.split(" (")[0].replace(" fine-grained", "")


@pytest.mark.parametrize("rel", FILES)
def test_a_key_in_any_text_file_is_found(tmp_path: Path, rel: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"// config\nconst key = '{AWS_KEY}';\n", encoding="utf-8")

    findings = security_gate.scan_repo(tmp_path, secrets_only=True)

    assert [(f.path, f.line, f.message) for f in findings] == [(rel, 2, "Potential AWS access key")]


@pytest.mark.parametrize("label", sorted(SAMPLES))
def test_both_scanners_find_every_credential_shape(tmp_path: Path, label: str) -> None:
    line = SAMPLES[label]

    gate = security_gate.exact_secrets("conf/settings.txt", f"x = 1\n{line}\n")

    assert [(f.line, f.message) for f in gate] == [(2, _message(label))]
    (tmp_path / "settings.txt").write_text(f"x = 1\n{line}\n", encoding="utf-8")
    repo = [
        f
        for f in repo_scan.run_checks(
            tmp_path, profile="default", changed_only=False, diff_base="", baseline=[]
        )
        if f.check == "secret_scan" and f.code != "high_entropy_secret"
    ]
    assert [(f.line, f.code) for f in repo] == [
        (2, security_gate.credential_label(_message(label)))
    ]


def test_the_two_scanners_read_one_catalogue() -> None:
    labels = {shape.label for shape in security_gate.CREDENTIAL_SHAPES}
    messages = {shape.message for shape in security_gate.CREDENTIAL_SHAPES}

    assert security_gate.EXACT_SECRET_MESSAGES == messages
    assert labels <= {label for label, _pattern in repo_scan.SECRET_PATTERNS}
    for shape in security_gate.CREDENTIAL_SHAPES:
        assert (shape.label, shape.pattern) in repo_scan.SECRET_PATTERNS
        assert ("SEC_SECRET_PATTERN", shape.pattern, shape.message) in (
            security_gate.SECRET_PATTERNS
        )


def test_a_name_based_guess_stays_out_of_other_languages(tmp_path: Path) -> None:
    # `password = "..."` is a guess: it is read where it was before, not in every language.
    guess = _join("const pass", "word = ", '"hunter2', 'hunter2";\n')
    (tmp_path / "app.js").write_text(guess, encoding="utf-8")
    # The same line in a Python file is still read as a guess.
    (tmp_path / "app.py").write_text(guess.replace("const ", ""), encoding="utf-8")

    findings = security_gate.scan_repo(tmp_path)

    assert [f for f in findings if f.path == "app.js"] == []
    assert [f.message for f in findings if f.path == "app.py"] == ["Potential hardcoded credential"]


def test_a_binary_file_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01" + AWS_KEY.encode() + b"\xff\xfe")

    assert security_gate.scan_repo(tmp_path, secrets_only=True) == []


def test_skipped_folders_stay_skipped(tmp_path: Path) -> None:
    for folder in ("node_modules/pkg", "dist", ".venv/lib"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "x.js").write_text(f"k='{AWS_KEY}'\n", encoding="utf-8")

    assert security_gate.scan_repo(tmp_path, secrets_only=True) == []
