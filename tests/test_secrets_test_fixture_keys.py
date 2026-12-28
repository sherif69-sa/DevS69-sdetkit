"""A private key in a directory that holds tests is a test fixture: listed, not counted.

TLS and signing tests need a private key, and projects commit a throwaway one for them:
psf/requests keeps four under `tests/certs/`. The secrets scan counted them as committed
credentials, so `gate fast` and `doctor` read NO_SHIP for requests (the field corpus run of
2026-12-14). A private key in a test directory is now SEC_TEST_FIXTURE_KEY at info level: the
secrets step and doctor name it without failing, `sdetkit attack` lists it as a minor finding,
and the history scan and `verify change` leave it out.

A test directory is one named testdata, test_data, test-data, __tests__ or __fixtures__, or one
named test, tests, spec or specs that holds code: a deployment's `test` environment
(deploy/test/, k8s/overlays/test/) holds live keys and configuration, not tests. Every other
credential is counted wherever it is, a private key outside a test directory and any token
inside one.

The keys are assembled at run time, so this file holds none itself.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import change_verifier, doctor_tools, policy, test_bootstrap
from sdetkit import lanes as lane
from sdetkit.front_door import code_security
from sdetkit.gates import gate, security_gate
from sdetkit.repo_model import build_repo_model


def _pem(kind: str = "") -> str:
    begin, end = "-----BEGIN ", "-----END "
    return f"{begin}{kind}PRIVATE KEY-----\nMIIBfixture\n{end}{kind}PRIVATE KEY-----\n"


AWS_KEY = "".join(("AKIA", "Q7XK2MPL", "4ZRW9TBN"))
_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
# The test module next to the keys: it makes `tests/` a directory that holds tests.
_TESTS = {"tests/test_tls.py": "def test_tls():\n    pass\n"}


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

_CODE = "x = 1\n"


@pytest.mark.parametrize(
    ("rel", "code"),
    [
        # Each name that means tests wherever it is: no code needed.
        ("testdata/rsa.pem", None),
        ("test_data/rsa.pem", None),
        ("test-data/rsa.pem", None),
        ("__tests__/certs/k.pem", None),
        ("__fixtures__/k.pem", None),
        ("internal/crypto/testdata/rsa2048.pem", None),
        # A test, tests, spec or specs directory that holds code, at any depth below it.
        ("tests/certs/server.key", "tests/test_tls.py"),
        ("test/certs/server.key", "test/tls.test.js"),
        ("spec/certs/server.key", "spec/tls_spec.rb"),
        ("specs/certs/server.key", "specs/unit/tls.spec.ts"),
        # requests' own layout, Java's test resources, a Rust crate's tests, a monorepo package.
        ("tests/certs/expired/ca/ca-private.key", "tests/test_requests.py"),
        ("src/test/resources/keystore.pem", "src/test/java/TlsTest.java"),
        ("tests/data/key.pem", "tests/tls.rs"),
        ("packages/web/test/fixtures/key.pem", "packages/web/test/server.js"),
        # The directory name is matched without regard to case.
        ("Tests/ca.key", "Tests/TlsTests.cs"),
    ],
)
def test_a_private_key_in_a_test_directory_is_listed_not_counted(
    tmp_path: Path, rel: str, code: str | None
) -> None:
    root = _project(tmp_path / "p", {rel: _pem(), **({code: _CODE} if code else {})})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.severity, h.path, h.line) for h in hits] == [
        ("SEC_TEST_FIXTURE_KEY", "info", rel, 1)
    ]
    assert hits[0].message == security_gate.TEST_FIXTURE_KEY_MESSAGE
    assert hits[0].suggestion == security_gate.TEST_FIXTURE_KEY_FIX
    # The credential scan that the history scan and `verify change` read leaves it out too.
    assert security_gate.exact_secrets(rel, _pem(), root) == []


def test_the_names_that_mean_tests_are_the_documented_ones() -> None:
    assert security_gate.TEST_DATA_DIRECTORIES == {
        "testdata",
        "test_data",
        "test-data",
        "__tests__",
        "__fixtures__",
    }
    assert security_gate.TEST_CODE_DIRECTORIES == {"test", "tests", "spec", "specs"}


@pytest.mark.parametrize("kind", ["", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED "])
def test_every_kind_of_private_key_is_a_fixture_in_a_test_directory(
    tmp_path: Path, kind: str
) -> None:
    root = _project(tmp_path / "p", {"tests/keys/k.pem": _pem(kind), **_TESTS})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.line) for h in hits] == [("SEC_TEST_FIXTURE_KEY", 1)]


def test_each_key_in_a_bundle_is_listed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/chain.pem": _pem() + _pem("EC "), **_TESTS})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.line) for h in hits] == [
        ("SEC_TEST_FIXTURE_KEY", 1),
        ("SEC_TEST_FIXTURE_KEY", 4),
    ]


@pytest.mark.parametrize(
    ("rel", "others"),
    [
        ("certs/server.key", {}),
        # A test directory is a directory of that name: these only look like one.
        ("tests.pem", {}),
        ("certs/tests.key", {}),
        ("keys/test", {}),
        ("spec", {}),
        ("contest/server.key", {}),
        ("latest/server.key", {}),
        ("testing/server.key", {}),
        ("src/testsuite/server.key", {}),
        ("fixtures/server.key", {}),
        # A deployment's `test` environment: configuration and live keys, no code.
        ("deploy/test/tls/server.key", {"deploy/test/values.yaml": "replicas: 1\n"}),
        ("k8s/overlays/test/secrets/tls.key", {"k8s/overlays/test/kustomization.yaml": "a: 1\n"}),
        ("environments/test/ssh/id_ed25519", {"environments/test/main.tf": "a = 1\n"}),
        ("ansible/inventories/test/host_vars/web1/id_rsa", {}),
        # Shipped in the application's jar: the code is beside the `test` directory, not in it.
        ("src/main/resources/certs/test/server.key", {"src/main/java/App.java": "class App {}\n"}),
        # A `tests` directory of keys alone holds no tests.
        ("tests/certs/server.key", {}),
    ],
)
def test_a_private_key_anywhere_else_is_counted(
    tmp_path: Path, rel: str, others: dict[str, str]
) -> None:
    root = _project(tmp_path / "p", {rel: _pem(), **others})

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.rule_id, h.severity, h.path, h.line) for h in hits] == [
        ("SEC_SECRET_PATTERN", "error", rel, 1)
    ]
    assert [h.message for h in security_gate.exact_secrets(rel, _pem(), root)] == [
        "Potential PEM private key"
    ]


def test_without_the_repository_only_the_names_that_mean_tests_count() -> None:
    # `verify change` and the history scan pass the root; without it, no directory is read.
    assert security_gate.exact_secrets("testdata/k.pem", _pem()) == []
    assert [h.rule_id for h in security_gate.exact_secrets("tests/k.pem", _pem())] == [
        "SEC_SECRET_PATTERN"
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


def test_the_full_scan_counts_a_token_in_a_test_directory(tmp_path: Path) -> None:
    # The full scan reads YAML with its own pattern reader: a token there is counted too.
    root = _project(
        tmp_path / "p",
        {"tests/fixtures/settings.yaml": f"aws_access_key_id: {AWS_KEY}\n", **_TESTS},
    )

    hits = [h for h in security_gate.scan_repo(root) if h.path.endswith("settings.yaml")]

    assert [(h.rule_id, h.severity, h.message) for h in hits] == [
        ("SEC_SECRET_PATTERN", "error", "Potential AWS access key")
    ]


def test_the_full_scan_reads_a_key_in_a_test_source_file_as_a_fixture(tmp_path: Path) -> None:
    # A test module with the key in a string goes through the full scan's own pattern reader.
    root = _project(tmp_path / "p", {"tests/test_tls.py": f'KEY = """\n{_pem("RSA ")}"""\n'})

    hits = [h for h in security_gate.scan_repo(root) if "KEY" in h.rule_id or "SECRET" in h.rule_id]

    assert [(h.rule_id, h.severity, h.line) for h in hits] == [("SEC_TEST_FIXTURE_KEY", "info", 2)]


def test_a_fixture_key_and_a_real_key_are_each_read_as_what_they_are(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem(), **_TESTS}
    )

    hits = security_gate.scan_repo(root, secrets_only=True)

    assert [(h.path, h.rule_id) for h in hits] == [
        ("deploy/server.key", "SEC_SECRET_PATTERN"),
        ("tests/certs/server.key", "SEC_TEST_FIXTURE_KEY"),
    ]


# --- allowlists ---------------------------------------------------------------------------------


def test_an_allowlisted_fixture_key_is_not_listed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})
    [hit] = security_gate.scan_repo(root, secrets_only=True)
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": hit.rule_id, "path": hit.path, "fingerprint": hit.fingerprint}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert security_gate.scan_repo(root, allowlist_path=allowlist, secrets_only=True) == []


def test_an_allow_comment_made_for_the_old_rule_still_covers_the_key(tmp_path: Path) -> None:
    # The key was reported as SEC_SECRET_PATTERN before it was read as a fixture.
    text = f'# sdetkit: allow-security SEC_SECRET_PATTERN\nKEY = """{_pem("RSA ")}"""\n'
    root = _project(tmp_path / "p", {"tests/test_tls.py": text})

    assert security_gate.scan_repo(root, secrets_only=True) == []
    assert security_gate.main(["enforce", "--root", str(root), "--max-info", "0"]) == 0


def test_an_allowlist_entry_made_for_the_old_rule_still_covers_the_key(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": "SEC_SECRET_PATTERN", "path": "tests/certs/server.key"}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert security_gate.scan_repo(root, allowlist_path=allowlist, secrets_only=True) == []


def test_an_old_entry_with_a_fingerprint_still_covers_the_key(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})
    [hit] = security_gate.scan_repo(root, secrets_only=True)
    [old] = security_gate._as_reported_before(hit, root)
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": old.rule_id, "path": old.path, "fingerprint": old.fingerprint}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert security_gate.scan_repo(root, allowlist_path=allowlist, secrets_only=True) == []


# --- what each command makes of them ------------------------------------------------------------


def test_the_command_lists_a_fixture_key_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})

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
    # `--fail-on low` fails on any counted finding, info included; a fixture key is not counted
    # (it failed `--fail-on low` before 2026-12-17, against the rule's own promise).
    assert (
        security_gate.main(["scan", "--root", str(root), "--secrets-only", "--fail-on", "low"]) == 0
    )


def test_the_commands_text_shows_the_counted_key_before_the_fixtures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Sixteen fixtures sort before src/: the text shows fifteen findings, the counted one first.
    files = {f"spec/fixtures/k{i:02}.pem": _pem() for i in range(16)}
    root = _project(
        tmp_path / "p", {**files, "spec/tls_spec.rb": _CODE, "src/config/prod.pem": _pem()}
    )

    rc = security_gate.main(["scan", "--root", str(root), "--secrets-only"])

    top = capsys.readouterr().out.split("top findings:\n", 1)[1].splitlines()
    assert rc == 1
    assert top[0] == "- [error] SEC_SECRET_PATTERN src/config/prod.pem:1 Potential PEM private key"
    assert len(top) == 15


def test_gate_fasts_secrets_step_names_a_fixture_key_and_passes(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})

    step = gate._secrets_step(root)

    note = "not counted, as test fixtures: the private keys in tests/certs/server.key"
    assert (step["ok"], step["rc"], step["note"]) == (True, 0, note)
    assert step["stdout"] == f"{note}\n"


def test_gate_fasts_secrets_step_fails_on_a_real_key_and_names_the_fixtures_after_it(
    tmp_path: Path,
) -> None:
    fixtures = {f"tests/certs/k{i:02}.key": _pem() for i in range(20)}
    root = _project(tmp_path / "p", {**fixtures, "deploy/server.key": _pem(), **_TESTS})

    step = gate._secrets_step(root)

    assert (step["ok"], step["rc"]) == (False, 1)
    # The credential that failed the step first, the fixtures in one line after it: the first
    # line and the tail that `sdetkit attack` quotes both name it.
    assert step["stdout"].splitlines() == [
        "deploy/server.key:1: SEC_SECRET_PATTERN Potential PEM private key",
        "not counted, as test fixtures: the private keys in tests/certs/k00.key, "
        "tests/certs/k01.key, tests/certs/k02.key and 17 more",
    ]


def test_gate_fasts_text_and_summary_show_the_note(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/certs/server.key": _pem(), **_TESTS})
    step = {"id": "secrets", **gate._secrets_step(root)}
    payload = {"ok": True, "steps": [step], "failed_steps": [], "skipped_steps": []}

    note = "not counted, as test fixtures: the private keys in tests/certs/server.key"
    assert f"  note: {note}" in gate._format_text(payload).splitlines()
    assert f"- `secrets`: {note}" in gate._format_md(payload).splitlines()


def test_doctor_names_fixture_keys_in_the_scans_detail_and_passes(tmp_path: Path) -> None:
    files = {f"tests/certs/{name}.key": _pem() for name in ("a", "b", "c", "d")}
    root = _project(tmp_path / "p", {**files, **_TESTS})
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.tool, run.status, run.findings, run.exit_code) == ("secrets scan", "passed", 0, 0)
    assert run.summary == (
        "no findings; not counted, as test fixtures: the private keys in tests/certs/a.key, "
        "tests/certs/b.key, tests/certs/c.key and 1 more"
    )
    assert runner.report.findings == []


def test_doctor_names_three_fixture_files_without_a_remainder(tmp_path: Path) -> None:
    files = {f"tests/certs/{name}.key": _pem() for name in ("a", "b", "c")}
    root = _project(tmp_path / "p", {**files, **_TESTS})
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    assert runner.report.runs[0].summary == (
        "no findings; not counted, as test fixtures: the private keys in tests/certs/a.key, "
        "tests/certs/b.key, tests/certs/c.key"
    )


def test_doctor_counts_real_keys_next_to_a_fixture(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {
            "tests/certs/server.key": _pem(),
            "deploy/server.key": _pem(),
            "deploy/test/tls.key": _pem(),
            **_TESTS,
        },
    )
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.status, run.findings, run.exit_code) == ("failed", 2, 1)
    assert run.summary == (
        "2 findings; not counted, as test fixtures: the private keys in tests/certs/server.key"
    )
    assert [(f.file, f.code) for f in runner.report.findings] == [
        ("deploy/server.key", "SEC_SECRET_PATTERN"),
        ("deploy/test/tls.key", "SEC_SECRET_PATTERN"),
    ]


def test_doctor_without_a_fixture_key_says_what_it_always_said(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"deploy/server.key": _pem()})
    runner = doctor_tools._Runner(root, timeout=None, progress=None)

    runner.secrets()

    [run] = runner.report.runs
    assert (run.status, run.findings, run.summary) == ("failed", 1, "")


def test_polyglot_leaves_fixture_keys_out_of_its_key_scan(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/server.key": _pem(), **_TESTS}
    )

    assert [item["path"] for item in test_bootstrap._key_scan_findings(root)] == [
        "deploy/server.key"
    ]


def test_attack_lists_fixture_keys_as_one_minor_finding_and_passes(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p", {"tests/certs/a.key": _pem(), "tests/certs/b.key": _pem(), **_TESTS}
    )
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


def test_a_policy_snapshot_does_not_count_a_fixture_key(tmp_path: Path) -> None:
    # A key that moved from SEC_SECRET_PATTERN to the fixture rule is no new security finding.
    root = _project(
        tmp_path / "p", {"tests/certs/server.key": _pem(), "deploy/a.key": _pem(), **_TESTS}
    )

    counts = policy._snapshot(root)["security"]["rule_counts"]

    assert counts.get("SEC_SECRET_PATTERN") == 1
    assert "SEC_TEST_FIXTURE_KEY" not in counts


# --- the history scan and `verify change` -------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    done = subprocess.run([*_GIT, *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def test_a_deleted_fixture_key_is_not_reported_from_history(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {"tests/certs/server.key": _pem(), "deploy/server.key": _pem(), **_TESTS},
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "keys")
    (root / "tests" / "certs" / "server.key").unlink()
    (root / "deploy" / "server.key").unlink()
    _git(root, "commit", "-qam", "drop the keys")

    found, history = security_gate.scan_git_history(root)

    assert [(f.rule_id, f.path) for f in found] == [("SEC_SECRET_IN_HISTORY", "deploy/server.key")]
    assert history.status == security_gate.HISTORY_READ


def test_verify_change_leaves_out_a_fixture_key_and_counts_an_environments_key(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "p", {**_TESTS, "deploy/test/values.yaml": "replicas: 1\n"})
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    _project(root, {"tests/certs/new.key": _pem(), "deploy/test/tls.key": _pem()})
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "keys")
    head = _git(root, "rev-parse", "HEAD")
    changed = [
        {"path": path, "old_path": path, "status": "A"}
        for path in ("deploy/test/tls.key", "tests/certs/new.key")
    ]

    items = change_verifier.added_credentials(
        root, {"base_sha": base, "head_sha": head, "changed": changed}
    )

    assert items == ["deploy/test/tls.key:1 (Potential PEM private key)"]
