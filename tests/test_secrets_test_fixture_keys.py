"""A private key under a test directory is a test fixture: listed, not counted.

TLS and signing tests need a private key, and projects commit a throwaway one for them:
psf/requests keeps four under `tests/certs/`. The secrets scan counted them as committed
credentials, so `gate fast` and `doctor` read NO_SHIP for requests (the field corpus run of
2026-12-14). A private key in a test directory is now SEC_TEST_FIXTURE_KEY at info level: the
secrets step and doctor name it without failing, `sdetkit attack` lists it as a minor finding,
and the history scan and `verify change` leave it out. Every other credential is counted
wherever it is, a private key outside a test directory and any token inside one.

The keys are assembled at run time, so this file holds none itself.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import doctor_tools, test_bootstrap
from sdetkit import lanes as lane
from sdetkit.front_door import code_security
from sdetkit.gates import gate, security_gate
from sdetkit.repo_model import build_repo_model


def _pem(kind: str = "") -> str:
    begin, end = "-----BEGIN ", "-----END "
    return f"{begin}{kind}PRIVATE KEY-----\nMIIBfixture\n{end}{kind}PRIVATE KEY-----\n"


AWS_KEY = "".join(("AKIA", "Q7XK2MPL", "4ZRW9TBN"))
_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root.resolve()


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


# --- which keys are test fixtures ---------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        *(f"{name}/certs/server.key" for name in sorted(security_gate.TEST_DIRECTORIES)),
        # requests' own layout, Java's test resources, Go's testdata deep in a package.
        "tests/certs/expired/ca/ca-private.key",
        "src/test/resources/keystore.pem",
        "internal/crypto/testdata/rsa2048.pem",
        # The directory name is matched without regard to case.
        "Tests/ca.key",
    ],
)
def test_a_private_key_under_a_test_directory_is_listed_not_counted(
    tmp_path: Path, rel: str
) -> None:
    root = _project(tmp_path / "p", {rel: _pem()})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.severity, h.path, h.line) for h in hits] == [
        ("SEC_TEST_FIXTURE_KEY", "info", rel, 1)
    ]
    assert hits[0].message == security_gate.TEST_FIXTURE_KEY_MESSAGE
    assert hits[0].suggestion == security_gate.TEST_FIXTURE_KEY_FIX
    # The credential scan that the history scan and `verify change` read leaves it out.
    assert security_gate.exact_secrets(rel, _pem()) == []


@pytest.mark.parametrize("kind", ["", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED "])
def test_every_kind_of_private_key_is_a_fixture_in_a_test_directory(
    tmp_path: Path, kind: str
) -> None:
    root = _project(tmp_path / "p", {"tests/keys/k.pem": _pem(kind)})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.line) for h in hits] == [("SEC_TEST_FIXTURE_KEY", 1)]


@pytest.mark.parametrize(
    "rel",
    [
        "certs/server.key",
        # A test directory is a directory of that name: these only look like one.
        "tests.pem",
        "certs/tests.key",
        "keys/test",
        "spec",
        "contest/server.key",
        "latest/server.key",
        "testing/server.key",
        "src/testsuite/server.key",
        "fixtures/server.key",
    ],
)
def test_a_private_key_anywhere_else_is_counted(tmp_path: Path, rel: str) -> None:
    root = _project(tmp_path / "p", {rel: _pem()})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.severity, h.path, h.line) for h in hits] == [
        ("SEC_SECRET_PATTERN", "error", rel, 1)
    ]
    assert [h.message for h in security_gate.exact_secrets(rel, _pem())] == [
        "Potential PEM private key"
    ]


@pytest.mark.parametrize(
    "line",
    [
        f'ACCESS_KEY = "{AWS_KEY}"',
        "token: " + "".join(("ghp_", "a1B2c3D4e5", "F6g7H8i9J0", "k1L2m3N4o5", "P6q7R8")),
    ],
)
def test_a_token_in_a_test_directory_is_counted(tmp_path: Path, line: str) -> None:
    # A test that talks to a real service holds a real token: only private keys are fixtures.
    root = _project(tmp_path / "p", {"tests/test_api.py": f"{line}\n"})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.severity) for h in hits] == [("SEC_SECRET_PATTERN", "error")]


def test_the_full_scan_reads_a_key_in_a_test_source_file_as_a_fixture(tmp_path: Path) -> None:
    # A test module with the key in a string goes through the full scan's own pattern reader.
    root = _project(tmp_path / "p", {"tests/test_tls.py": f'KEY = """\n{_pem("RSA ")}"""\n'})

    hits = [h for h in security_gate.scan_repo(root) if "KEY" in h.rule_id or "SECRET" in h.rule_id]

    assert [(h.rule_id, h.severity, h.line) for h in hits] == [("SEC_TEST_FIXTURE_KEY", "info", 2)]


def test_a_fixture_key_and_a_real_key_are_each_read_as_what_they_are(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem()})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.path, h.rule_id) for h in hits] == [
        ("deploy/server.key", "SEC_SECRET_PATTERN"),
        ("tests/certs/server.key", "SEC_TEST_FIXTURE_KEY"),
    ]


def test_an_allowlisted_fixture_key_is_not_listed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem()})
    [hit] = security_gate.scan_repo(root, secrets_only=True)
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": hit.rule_id, "path": hit.path, "fingerprint": hit.fingerprint}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert security_gate.scan_repo(root, allowlist_path=allowlist, secrets_only=True) == []


# --- what each command makes of them ------------------------------------------------------------


def test_the_command_lists_a_fixture_key_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem()})

    rc = security_gate.main(["scan", "--root", str(root), "--secrets-only", "--format", "json"])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert [(f["rule_id"], f["severity"], f["path"]) for f in payload["findings"]] == [
        ("SEC_TEST_FIXTURE_KEY", "info", "tests/certs/server.key")
    ]
    rc = security_gate.main(["scan", "--root", str(root), "--secrets-only"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[info] SEC_TEST_FIXTURE_KEY tests/certs/server.key:1" in out
    # `--fail-on low` fails on any finding, info included.
    assert (
        security_gate.main(["scan", "--root", str(root), "--secrets-only", "--fail-on", "low"]) == 1
    )


def test_gate_fasts_secrets_step_names_a_fixture_key_and_passes(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem()})

    step = gate._secrets_step(root)

    assert (step["ok"], step["rc"]) == (True, 0)
    assert step["stdout"] == (
        "tests/certs/server.key:1: SEC_TEST_FIXTURE_KEY "
        f"{security_gate.TEST_FIXTURE_KEY_MESSAGE} (not counted)\n"
    )


def test_gate_fasts_secrets_step_fails_on_a_real_key_and_still_names_the_fixture(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem()})

    step = gate._secrets_step(root)

    assert (step["ok"], step["rc"]) == (False, 1)
    assert step["stdout"].splitlines() == [
        "deploy/server.key:1: SEC_SECRET_PATTERN Potential PEM private key",
        "tests/certs/server.key:1: SEC_TEST_FIXTURE_KEY "
        f"{security_gate.TEST_FIXTURE_KEY_MESSAGE} (not counted)",
    ]


def test_doctor_names_fixture_keys_in_the_scans_detail_and_passes(tmp_path: Path) -> None:
    files = {f"tests/certs/{name}.key": _pem() for name in ("a", "b", "c", "d")}
    root = _project(tmp_path / "p", files)
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.tool, run.status, run.findings, run.exit_code) == ("secrets scan", "passed", 0, 0)
    assert run.summary == (
        "no findings; not counted, as test fixtures: the private keys in tests/certs/a.key, "
        "tests/certs/b.key, tests/certs/c.key and 1 more"
    )
    assert runner.report.findings == []


def test_doctor_counts_a_real_key_next_to_a_fixture(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem()})
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.status, run.findings, run.exit_code) == ("failed", 1, 1)
    assert run.summary == (
        "1 finding; not counted, as test fixtures: the private keys in tests/certs/server.key"
    )
    assert [(f.file, f.code) for f in runner.report.findings] == [
        ("deploy/server.key", "SEC_SECRET_PATTERN")
    ]


def test_doctor_without_a_fixture_key_says_what_it_always_said(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"deploy/server.key": _pem()})
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.status, run.findings, run.summary) == ("failed", 1, "")


def test_polyglot_leaves_fixture_keys_out_of_its_key_scan(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem()})

    assert [item["path"] for item in test_bootstrap._key_scan_findings(root)] == [
        "deploy/server.key"
    ]


def test_attack_lists_fixture_keys_as_one_minor_finding_and_passes(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/a.key": _pem(), "tests/certs/b.key": _pem()})
    evidence = tmp_path / "evidence"
    evidence.mkdir()

    record = dict(
        code_security.LANE.run(
            build_repo_model(root), lane.LaneContext(root=root, evidence_dir=evidence)
        )
    )

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    [finding] = record["findings"]
    assert finding["severity"] == "minor"
    assert finding["rule_id"] == "security.SEC_TEST_FIXTURE_KEY"
    assert finding["evidence"] == "tests/certs/a.key:1, tests/certs/b.key:1"
    assert finding["fix"] == security_gate.TEST_FIXTURE_KEY_FIX


# --- the history scan ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run([*_GIT, *args], cwd=root, check=True, capture_output=True, text=True)


def test_a_deleted_fixture_key_is_not_reported_from_history(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem(), "x": "1\n"}
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "keys")
    (root / "tests" / "certs" / "server.key").unlink()
    (root / "deploy" / "server.key").unlink()
    _git(root, "commit", "-qam", "drop the keys")

    found = security_gate.scan_git_history(root)

    assert [(f.rule_id, f.path) for f in found] == [("SEC_SECRET_IN_HISTORY", "deploy/server.key")]
