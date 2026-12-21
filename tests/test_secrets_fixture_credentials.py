"""Made-up credentials in tests and docs are listed, not counted (field corpus, 2026-12-17).

Tests log in to mock servers with passwords they make up (httpx's `password="password123"`,
RFC 2617's `CircleOfLife`), and docs show placeholder tokens (typer's `pypi-...` slug). The
scan counted each as a hardcoded credential, so `sdetkit attack` read NO_SHIP on httpx and typer.
A credential guess whose value is word-like, in a test directory or a docs location, is now
SEC_TEST_FIXTURE_CREDENTIAL at info level: listed, not counted.

What stays counted, wherever it is: a credential with a fixed shape (AWS, GitHub, PEM keys), a
value that looks random (16 or more characters with a letter and a digit or both cases; a uuid),
a word-like literal in the shipped source, and anything in a named env file (.env, .env.*,
*.env), which is never a test fixture or a docs page.

"Listed, not counted" is a flag on each finding (`counted: false`), and every count reads it:
`security scan --fail-on`, `security enforce` and its budgets, `policy` snapshots and the
code_security lane. A scan JSON written before the flag existed counts every finding.

Every credential-like line here is assembled at run time, so this file holds none.
"""

from __future__ import annotations

import json
import random
import string
import uuid
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit import policy
from sdetkit.front_door import attack, code_security
from sdetkit.gates import credential_values, security_gate
from sdetkit.repo_model import build_repo_model

PW = "pass" + "word"
TOKEN = "to" + "ken"
SECRET = "sec" + "ret"
API_KEY = "api" + "_key"
BASE62 = string.ascii_letters + string.digits
HEX = "0123456789abcdef"
AWS_KEY = "".join(("AKIA", "Q7XK2MPL", "4ZRW9TBN"))
GITHUB_TOKEN = "".join(("ghp_", "a1B2c3D4e5", "F6g7H8i9J0", "k1L2m3N4o5", "P6q7R8"))
# The test module next to the fixtures: it makes `tests/` a directory that holds tests.
_TESTS = {"tests/test_tls.py": "def test_tls():\n    pass\n"}
FIXTURE = "SEC_TEST_FIXTURE_CREDENTIAL"
# typer's docs placeholder: `pypi-`, a made-up word, and `deadbeef` with four digits.
TYPER_PLACEHOLDER = "pypi-" + "wubalubadubdub" + "-deadbeef" + "1234"


def _token(length: int, alphabet: str = BASE62, seed: str = "token") -> str:
    rng = random.Random(f"{seed}:{length}:{alphabet}")
    while True:
        value = "".join(rng.choice(alphabet) for _ in range(length))
        if any(c.isdigit() for c in value) and any(c.isalpha() for c in value):
            return value


def _letters(length: int, seed: str = "letters") -> str:
    """Random mixed-case letters with no digit: random, though no digit says so."""

    rng = random.Random(seed)
    while True:
        value = "".join(rng.choice(string.ascii_letters) for _ in range(length))
        if any(c.isupper() for c in value) and any(c.islower() for c in value):
            return value


def _uuid(seed: int) -> str:
    return str(uuid.UUID(int=random.Random(seed).getrandbits(128), version=4))


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root.resolve()


def _secrets(root: Path, allowlist: Path | None = None) -> list[tuple[str, str, int, bool]]:
    return [
        (hit.rule_id, hit.path, hit.line, hit.counted)
        for hit in security_gate.scan_repo(root, allowlist_path=allowlist)
        if hit.rule_id in {"SEC_SECRET_PATTERN", FIXTURE}
    ]


def _lane(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(code_security.LANE.run(build_repo_model(root), ctx))


def _pem() -> str:
    begin, end = "-----BEGIN ", "-----END "
    return f"{begin}PRIVATE KEY-----\nMIIBfixture\n{end}PRIVATE KEY-----\n"


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


# httpx's digest-auth tests: made-up passwords against a mock transport, and RFC 2617's example.
HTTPX_TESTS = (
    "import httpx\n\n\n"
    "def test_digest(app):\n"
    f'    auth = httpx.DigestAuth(username="user", {PW}="{PW}123")\n'
    f'    auth = httpx.DigestAuth(username="user", {PW}="{PW}123")\n'
    f'    auth = httpx.DigestAuth(username="user", {PW}="{PW}123")\n\n\n'
    "def test_rfc_2069():\n"
    f'    auth = httpx.DigestAuth(username="Mufasa", {PW}="CircleOfLife")\n'
)
TYPER_DOCS = (
    "Let's say your new API token is shown here.\n\n"
    "```console\n"
    f"$ export UV_PUBLISH_{TOKEN.upper()}={TYPER_PLACEHOLDER}\n"
    "```\n"
)


# --- what is listed --------------------------------------------------------------------------


def test_made_up_passwords_in_a_test_are_listed_and_the_scan_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p", {"tests/test_auth.py": HTTPX_TESTS})

    hits = [h for h in security_gate.scan_repo(root) if h.rule_id == FIXTURE]

    assert [(h.path, h.line, h.severity, h.counted) for h in hits] == [
        ("tests/test_auth.py", line, "info", False) for line in (5, 6, 7, 11)
    ]
    assert hits[0].message == security_gate.MADE_UP_VALUE_MESSAGE
    assert hits[0].suggestion == security_gate.MADE_UP_VALUE_FIX
    assert security_gate.main(["scan", "--root", str(root)]) == 0
    assert security_gate.main(["scan", "--root", str(root), "--fail-on", "low"]) == 0
    out = capsys.readouterr().out
    assert f"[info] {FIXTURE} tests/test_auth.py:5" in out
    assert "(not counted)" in out


def test_the_lane_lists_made_up_passwords_as_one_minor_finding_and_passes(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/test_auth.py": HTTPX_TESTS})

    record = _lane(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    [finding] = record["findings"]
    assert (finding["rule_id"], finding["severity"]) == (f"security.{FIXTURE}", "minor")
    assert finding["message"].startswith("4 info-level findings")
    assert finding["fix"] == security_gate.MADE_UP_VALUE_FIX


def test_a_placeholder_token_in_the_docs_is_listed_and_attack_reads_ship(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"docs/tutorial/package.md": TYPER_DOCS})

    out = tmp_path / "attack.json"
    rc = attack.main(["--root", str(root), "--lane", "code_security", "--format", "json",
                      "--out", str(out)])  # fmt: skip

    assert _secrets(root) == [(FIXTURE, "docs/tutorial/package.md", 4, False)]
    assert (rc, json.loads(out.read_text(encoding="utf-8"))["decision"]) == (0, "SHIP")


@pytest.mark.parametrize(
    "rel",
    [
        "docs/guide.txt",
        "doc/setup.yaml",
        "docs_src/tutorial001.py",
        "examples/client.py",
        "packages/web/Docs/auth.py",
        "README.md",
        "notes/CHANGES.md",
    ],
)
def test_docs_locations_list_a_made_up_value(tmp_path: Path, rel: str) -> None:
    line = f'{PW} = "{PW}123"\n' if rel.endswith(".py") else f"{PW}: {PW}123\n"
    root = _project(tmp_path / "p", {rel: line})

    assert _secrets(root) == [(FIXTURE, rel, 1, False)]


def test_a_typer_like_made_up_password_in_a_test_is_listed(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {
            "tests/test_prompt.py": (
                "def test_prompt(runner):\n"
                f'    result = runner.invoke(app, {PW}="{SECRET}{PW}")\n'
                f'    assert "{PW.title()}: {SECRET}{PW}" not in result.output\n'
            )
        },
    )

    # The keyword is a value, listed; the assertion's text is prose, not a value.
    assert _secrets(root) == [(FIXTURE, "tests/test_prompt.py", 2, False)]


# --- what stays counted ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "text", "others"),
    [
        # A token a test sends to a real service looks random: counted.
        ("tests/test_api.py", f'{TOKEN} = "{_token(32)}"\n', _TESTS),
        ("tests/test_api.py", f'{API_KEY} = "{_token(32, HEX)}"\n', _TESTS),
        ("tests/test_billing.py", f'{API_KEY} = "{_letters(20)}"\n', _TESTS),
        ("tests/test_api.py", f'{TOKEN} = "{_uuid(1)}"\n', _TESTS),
        # A deployment's test environment holds no code: it is no test directory.
        ("deploy/test/.env", f"DB_{PW.upper()}=hunter2hunter2\n", {}),
        ("deploy/test/values.yaml", f"db:\n  {PW}: hunter2hunter2\n", {}),
        # A named env file is never a fixture, even in a directory that holds tests.
        ("tests/.env", f"DB_{PW.upper()}=hunter2hunter2\n", _TESTS),
        ("tests/fixtures/prod.env", f"DB_{PW.upper()}=hunter2hunter2\n", _TESTS),
        ("docs/.env.production", f"DB_{PW.upper()}=hunter2hunter2\n", {}),
        # A `tests` folder of configuration alone holds no tests.
        ("tests/config.yaml", f"{PW}: hunter2hunter2\n", {"tests/.env": "X=1\n"}),
        # A live-looking token pasted into a README is counted.
        ("README.md", f"export STRIPE_{SECRET.upper()}={_token(24)}\n", {}),
        ("README.md", f"export HEROKU_{API_KEY.upper()}={_uuid(2)}\n", {}),
        ("README.md", f"export LD_{API_KEY.upper()}=sdk-{_uuid(3)}\n", {}),
        ("docs/setup.md", f"```console\n$ export {API_KEY.upper()}={_uuid(4).upper()}\n```\n",
         {}),
        ("tests/test_ld.py", f'{API_KEY} = "sdk-{_uuid(5)}"\n', _TESTS),
        # A word-like literal in the shipped source is counted.
        ("src/pkg/settings.py", f'{PW} = "changeme1234"\n', {}),
    ],
)  # fmt: skip
def test_a_random_value_a_named_env_file_or_the_source_is_counted(
    tmp_path: Path, rel: str, text: str, others: dict[str, str]
) -> None:
    root = _project(tmp_path / "p", {rel: text, **others})

    found = [hit for hit in _secrets(root) if hit[1] == rel]

    assert [(rule, counted) for rule, _path, _line, counted in found] == [
        ("SEC_SECRET_PATTERN", True)
    ]
    assert security_gate.main(["scan", "--root", str(root), "--fail-on", "high"]) == 1


def test_a_random_value_in_a_test_fails_the_lane_with_a_fix_for_tests(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/test_api.py": f'{TOKEN} = "{_token(32)}"\n'})

    record = _lane(root, tmp_path)

    assert record["status"] == lane.FAILED
    [finding] = [f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_PATTERN"]
    assert finding["fix"] == security_gate.RANDOM_IN_TESTS_FIX


@pytest.mark.parametrize(
    "line",
    [
        f'ACCESS_KEY = "{AWS_KEY}"',
        f"{TOKEN}: {GITHUB_TOKEN}",
        f'{PW} = "{AWS_KEY}"',
    ],
)
def test_a_fixed_shape_in_a_test_is_counted(tmp_path: Path, line: str) -> None:
    root = _project(tmp_path / "p", {"tests/test_api.py": f"{line}\n"})

    hits = [h for h in security_gate.scan_repo(root) if h.rule_id.startswith("SEC_")]

    assert any(h.rule_id == "SEC_SECRET_PATTERN" and h.counted for h in hits)
    assert security_gate.main(["scan", "--root", str(root), "--fail-on", "high"]) == 1


# --- random or word-like ---------------------------------------------------------------------

ALPHABETS = {
    "base62": BASE62,
    "base64url": BASE62 + "-_",
    "base64": BASE62 + "+/",
}


@pytest.mark.parametrize("alphabet", sorted(ALPHABETS))
@pytest.mark.parametrize("length", [16, 20, 24, 32])
def test_random_tokens_read_random(alphabet: str, length: int) -> None:
    rng = random.Random(f"calibration:{alphabet}:{length}")
    tokens = ["".join(rng.choice(ALPHABETS[alphabet]) for _ in range(length)) for _ in range(1000)]

    word_like = [t for t in tokens if not credential_values.looks_random(t)]

    assert word_like == []


@pytest.mark.parametrize(("alphabet", "length"), [(HEX, 32), (HEX, 40), (HEX, 64),
                                                  (HEX.upper(), 40)])  # fmt: skip
def test_random_hex_keys_read_random(alphabet: str, length: int) -> None:
    rng = random.Random(f"calibration:{alphabet}:{length}")
    tokens = ["".join(rng.choice(alphabet) for _ in range(length)) for _ in range(1000)]

    assert [t for t in tokens if not credential_values.looks_random(t)] == []


def test_uuids_and_hyphenated_hex_read_random() -> None:
    rng = random.Random("uuids")
    values = [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(1000)]
    values += [f"sdk-{value}" for value in values[:100]] + [v.upper() for v in values[:100]]
    values.append("1f3a" + "-9c2b" * 3)
    # Hex groups that spell words would read as a slug of words: a uuid is random all the same.
    values += ["-".join(("deadbeef", "cafe", "4fed", "bead", "0123456789ab")),
               "-".join(("dead", "beef", "cafe", "1234"))]  # fmt: skip

    assert [v for v in values if not credential_values.looks_random(v)] == []


@pytest.mark.parametrize(
    "value",
    [
        f"{PW}123",
        "CircleOfLife",
        f"{SECRET}{PW}",
        TYPER_PLACEHOLDER,
        f"your-api-{TOKEN}-here",
        "change-me-in-production",
        "correct-horse-battery-staple",
        "hunter2hunter2",
        "changeme1234",
        "Winter2024prod",
        "not-a-real-key",
        "deadbeef-cafebabe",
        # Words joined by hyphens or underscores, in one case, with a number.
        f"test_{PW}_123",
        f"TEST_{PW.upper()}_123",
        f"test-{PW}-123",
        "",
    ],
)
def test_made_up_values_read_word_like(value: str) -> None:
    assert credential_values.looks_random(value) is False


# --- every count reads the flag --------------------------------------------------------------


def _listed_only(tmp_path: Path) -> Path:
    return _project(
        tmp_path / "p",
        {"tests/certs/server.key": _pem(), "tests/test_auth.py": HTTPX_TESTS, **_TESTS},
    )


def test_a_project_with_listed_findings_only_passes_every_threshold(tmp_path: Path) -> None:
    root = _listed_only(tmp_path)
    assert {h.counted for h in security_gate.scan_repo(root)} == {False}

    for fail_on in ("low", "medium", "high", "critical", "warn", "error"):
        assert security_gate.main(["scan", "--root", str(root), "--fail-on", fail_on]) == 0


def test_security_enforce_with_its_defaults_passes_listed_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _listed_only(tmp_path)

    rc = security_gate.main(["enforce", "--root", str(root), "--format", "json"])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["counts"] == {"total": 0, "info": 0, "warn": 0, "error": 0}
    assert payload["not_counted"] == 5


def test_security_enforce_counts_a_counted_info_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p", {"src/pkg/mod.py": "def f():\n    print(1)\n"})

    rc = security_gate.main(["enforce", "--root", str(root), "--format", "json"])

    assert rc == 1
    assert json.loads(capsys.readouterr().out)["counts"]["info"] == 1


def test_a_scan_json_without_the_flag_counts_every_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A scan written before the flag existed: its fixture key must not read as not counted.
    item = {
        "rule_id": "SEC_TEST_FIXTURE_KEY",
        "severity": "info",
        "path": "tests/certs/server.key",
        "line": 1,
        "column": 0,
        "message": security_gate.TEST_FIXTURE_KEY_MESSAGE,
        "suggestion": "",
        "fingerprint": "abc",
    }
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"findings": [item]}), encoding="utf-8")
    new = tmp_path / "new.json"
    new.write_text(json.dumps({"findings": [{**item, "counted": False}]}), encoding="utf-8")

    assert security_gate.main(["enforce", "--root", str(tmp_path), "--scan-json", str(old)]) == 1
    assert security_gate.main(["enforce", "--root", str(tmp_path), "--scan-json", str(new)]) == 0
    loaded, _ = security_gate._load_scan_json(old)
    assert [hit.counted for hit in loaded] == [True]
    capsys.readouterr()


def test_the_scan_json_carries_the_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _listed_only(tmp_path)

    security_gate.main(["scan", "--root", str(root), "--format", "json"])

    findings = json.loads(capsys.readouterr().out)["findings"]
    assert {(f["rule_id"], f["counted"]) for f in findings} == {
        ("SEC_TEST_FIXTURE_KEY", False),
        (FIXTURE, False),
    }


def test_a_policy_snapshot_does_not_count_listed_findings(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {"tests/test_auth.py": HTTPX_TESTS, "src/pkg/settings.py": f'{PW} = "changeme1234"\n'},
    )

    counts = policy._snapshot(root)["security"]["rule_counts"]

    assert counts.get("SEC_SECRET_PATTERN") == 1
    assert FIXTURE not in counts


def test_the_lane_reads_the_flag_not_the_level() -> None:
    # A finding a later rule demotes keeps its level but is not counted: the lane lists it.
    items = [
        {"rule_id": "SEC_DANGEROUS_EVAL", "severity": "error", "path": "src/gen.py", "line": 3,
         "message": "Avoid eval()", "counted": False},
        {"rule_id": "SEC_OS_SYSTEM", "severity": "error", "path": "src/run.py", "line": 9,
         "message": "os.system"},
    ]  # fmt: skip

    findings = code_security._findings(items)

    assert [(f["rule_id"], f["severity"]) for f in findings] == [
        ("security.SEC_OS_SYSTEM", "blocker"),
        ("security.SEC_DANGEROUS_EVAL", "minor"),
    ]


def test_the_ops_security_check_does_not_count_listed_findings(tmp_path: Path) -> None:
    from sdetkit.ops import ops

    listed = ops._action_security_check({"root": str(_listed_only(tmp_path))})
    printed = _project(tmp_path / "printed", {"src/pkg/mod.py": "def f():\n    print(1)\n"})

    assert (listed["ok"], listed["counts"]) == (True, {"total": 5, "counted": 0})
    assert ops._action_security_check({"root": str(printed)})["ok"] is False


def test_security_check_does_not_fail_on_a_listed_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _listed_only(tmp_path)

    rc = security_gate.main(["check", "--root", str(root), "--include-info", "--fail-on", "low",
                             "--baseline", str(tmp_path / "none.json")])  # fmt: skip

    assert rc == 0
    capsys.readouterr()


# --- allow comments and allowlist entries made for the old finding ---------------------------


def test_an_allow_comment_made_for_the_old_rule_still_covers_it(tmp_path: Path) -> None:
    text = f'# sdetkit: allow-security SEC_SECRET_PATTERN\n{PW} = "{PW}123"\n'
    root = _project(tmp_path / "p", {"tests/test_login.py": text})

    assert _secrets(root) == []


def test_an_allowlist_entry_made_for_the_old_rule_still_covers_it(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/test_login.py": f'{PW} = "{PW}123"\n'})
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": "SEC_SECRET_PATTERN", "path": "tests/test_login.py", "line": 1}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert _secrets(root, allowlist) == []


def test_an_old_entry_with_a_fingerprint_still_covers_it(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"tests/test_login.py": f'{PW} = "{PW}123"\n'})
    old = security_gate.Finding(
        rule_id="SEC_SECRET_PATTERN",
        severity="error",
        path="tests/test_login.py",
        line=1,
        column=0,
        message="Potential hardcoded credential",
    )
    fingerprint = security_gate._fingerprint(
        old.rule_id, old.path, old.line, old.message, root=root
    )
    allowlist = tmp_path / "allow.json"
    entry = {"rule_id": old.rule_id, "path": old.path, "fingerprint": fingerprint}
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")

    assert _secrets(root, allowlist) == []
    # An entry for another line's old finding does not cover it.
    entry["fingerprint"] = "0" * 24
    allowlist.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")
    assert _secrets(root, allowlist) == [(FIXTURE, "tests/test_login.py", 1, False)]
