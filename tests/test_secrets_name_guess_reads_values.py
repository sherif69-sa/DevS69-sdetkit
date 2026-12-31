"""A credential guess by name needs a value (the field corpus run of attack, 2026-12-17).

`sdetkit security scan` guesses at credentials by name as well as by shape: a line with
`password = ...`, `API_TOKEN=...` or `api_key: ...`. The guess took any eight word characters
after the name for the value, so in code it read a variable, a call, an annotation or prose:
requests' `username, password = get_auth_from_url(proxy)` and `self.password = password`,
httpx's `token = b64encode(userpass).decode()`, typer's `password: Annotated[...]` and an
assertion's text. `sdetkit attack` counted 36 such blockers and read NO_SHIP on all three.

In Python (a .py file, or a python block in a Markdown file) the guess now needs a value: a
string literal bound to the name, by an assignment, an annotated assignment with a value, a
keyword argument or a parameter default. A name, a call, an attribute, a subscript or a bare
annotation is not one. Inside a comment or another string the guess stays when its value holds
a digit or looks random; inside a docstring, when it looks random. Every other file type reads
as before, because unquoted values are how a .env file, a shell script or YAML holds secrets.

A credential-named variable bound to a random-looking literal (`SECRET_KEY`, `client_secret`,
`private_key`, ...) is a credential too: since Q5 made SEC_HIGH_ENTROPY_STRING minor, a committed
random SECRET_KEY read SHIP. And a .py file that does not parse, which no code rule can read, is
listed as not read instead of passing in silence.

Every credential-like line here is assembled at run time, so this file holds none.
"""

from __future__ import annotations

import ast
import json
import random
import string
import time
import uuid
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import attack, code_security
from sdetkit.gates import credential_values, security_gate
from sdetkit.repo_model import build_repo_model

# The names the guesses read, assembled so this file holds no credential-like line.
PW = "pass" + "word"
TOKEN = "to" + "ken"
SECRET = "sec" + "ret"
API_KEY = "api" + "_key"
GUESS = "Potential hardcoded credential"
API_KEY_GUESS = "Potential hardcoded API key"
BASE62 = string.ascii_letters + string.digits
HEX = "0123456789abcdef"
# Django's get_random_secret_key() alphabet.
DJANGO = string.ascii_lowercase + string.digits + "!@#$%^&*(-_=+)"


def _token(length: int, alphabet: str = BASE62, seed: str = "token") -> str:
    """A random token (seeded), with a digit and, where the alphabet has them, both cases."""

    rng = random.Random(f"{seed}:{length}:{alphabet}")
    while True:
        value = "".join(rng.choice(alphabet) for _ in range(length))
        cased = not any(c.isupper() for c in alphabet) or (
            any(c.isupper() for c in value) and any(c.islower() for c in value)
        )
        if any(c.isdigit() for c in value) and any(c.isalpha() for c in value) and cased:
            return value


def _project(root: Path, files: dict[str, str | bytes]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
    return root.resolve()


def _secrets(root: Path) -> list[tuple[str, str, int, str]]:
    """(rule, path, line, message) of every credential finding of the full scan."""

    return [
        (hit.rule_id, hit.path, hit.line, hit.message)
        for hit in security_gate.scan_repo(root)
        if hit.rule_id in {"SEC_SECRET_PATTERN", "SEC_TEST_FIXTURE_CREDENTIAL"}
    ]


def _lane(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(code_security.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


# --- names, calls, attributes and annotations are not values ----------------------------------

# The shapes of requests' and httpx's code that the guess read as credentials, each a value
# the program reads at run time.
REQUESTS_SHAPES = (
    f"def basic(username, {PW}):\n"
    f"    if isinstance({PW}, str):\n"
    f'        {PW} = {PW}.encode("latin1")\n'
    f"    return {PW}\n\n\n"
    "class HTTPBasicAuth:\n"
    f"    def __init__(self, username, {PW}):\n"
    "        self.username = username\n"
    f"        self.{PW} = {PW}\n\n\n"
    "def socks(proxy):\n"
    f"    username, {PW} = get_auth_from_url(proxy)\n"
    f"    return SOCKSProxyManager(proxy, username=username, {PW}={PW})\n"
)
HTTPX_SHAPES = (
    f"def header(username, {PW}):\n"
    f'    userpass = b":".join((to_bytes(username), to_bytes({PW})))\n'
    f"    {TOKEN} = b64encode(userpass).decode()\n"
    f'    return f"Basic {{{TOKEN}}}"\n\n\n'
    "class DigestAuth:\n"
    f"    def __init__(self, username, {PW}):\n"
    f"        self._{PW} = to_bytes({PW})\n\n\n"
    "def netrc(auth_info):\n"
    f"    return build(username=auth_info[0], {PW}=auth_info[2])\n\n\n"
    "def from_url(request):\n"
    f"    username, {PW} = request.url.username, request.url.{PW}\n"
    f"    return BasicAuth(username=username, {PW}={PW})\n"
)
# typer's: a parameter annotated with its prompt, a settings field read from the environment,
# example code in a docstring, and a test that asserts the typed text is not echoed.
TYPER_SHAPES = (
    "def main(\n"
    "    name: str,\n"
    f"    {PW}: Annotated[str, typer.Option(prompt=True, hide_input=True)],\n"
    "):\n"
    '    """Log in.\n\n'
    "    **Example**\n\n"
    "    def login(\n"
    f"        {PW}: Annotated[str, typer.Option(prompt=True)],\n"
    "    ): ...\n"
    '    """\n\n\n'
    "class Settings(BaseSettings):\n"
    f"    github_{TOKEN}: SecretStr\n"
)
TYPER_TEST = (
    "def test_prompt(runner):\n"
    f'    result = runner.invoke(app, input="{SECRET}{PW}\\n")\n'
    f'    assert "{PW.title()}: {SECRET}{PW}" not in result.output\n'
)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("src/requests_like/auth.py", REQUESTS_SHAPES),
        ("httpx_like/_auth.py", HTTPX_SHAPES),
        ("typer_like/params.py", TYPER_SHAPES),
        ("tests/test_prompt.py", TYPER_TEST),
    ],
    ids=["requests", "httpx", "typer", "typer-test"],
)
def test_a_name_call_attribute_or_annotation_is_not_a_credential(
    tmp_path: Path, rel: str, text: str
) -> None:
    root = _project(tmp_path / "p", {rel: text, "tests/test_x.py": "def test_x():\n    pass\n"})

    # Each shape is a guess today: the regex still matches the line.
    assert any(security_gate._scan_text_patterns(rel, line) for line in text.splitlines())
    assert _secrets(root) == []


def test_the_lane_passes_on_requests_and_httpx_shapes(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p", {"src/pkg/auth.py": REQUESTS_SHAPES, "src/pkg/digest.py": HTTPX_SHAPES}
    )

    record = _lane(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED, record["findings"]
    assert not [f for f in record["findings"] if "SECRET" in f["rule_id"]]


def test_python_blocks_in_markdown_are_read_as_python(tmp_path: Path) -> None:
    # httpx's docs: a python example whose names are parameters and calls, and a REPL example.
    doc = (
        "# Authentication\n\n"
        "```python\n"
        "class MyCustomAuth(httpx.Auth):\n"
        "    def __init__(self, access_token, refresh_token, refresh_url):\n"
        f"        self.access_{TOKEN} = access_{TOKEN}\n"
        f"        self.refresh_{TOKEN} = refresh_{TOKEN}\n"
        "\n"
        "    def sync_auth_flow(self, request):\n"
        f"        {TOKEN} = sync_only_library.get_{TOKEN}(...)\n"
        "```\n\n"
        "```pycon\n"
        f">>> {PW} = keyring.get_{PW}('service', 'user')\n"
        "```\n"
    )
    root = _project(tmp_path / "p", {"docs/advanced/authentication.md": doc})

    assert security_gate._scan_text_patterns("docs/advanced/authentication.md", doc) != []
    assert _secrets(root) == []


def test_a_python_block_in_markdown_that_does_not_parse_keeps_a_quoted_value(
    tmp_path: Path,
) -> None:
    doc = (
        "```python\n"
        f'{PW} = "{_token(16, seed="md")}"\n'
        "if this is not python:\n"
        f"{TOKEN} = get_the_{TOKEN}\n"
        "```\n"
    )
    root = _project(tmp_path / "p", {"README.md": doc})

    assert _secrets(root) == [("SEC_SECRET_PATTERN", "README.md", 2, GUESS)]


# --- a literal bound to the name is a value, and stays counted ---------------------------------


def test_a_literal_bound_to_a_credential_name_in_the_source_is_counted(tmp_path: Path) -> None:
    token = _token(24, seed="source")
    settings = (
        f'API_{TOKEN.upper()} = "{token}"\n'
        f'{PW} = "changeme1234"\n\n\n'
        f'def connect(host, {PW}="hunter2hunter2"):\n'
        "    return host\n\n\n"
        f'connect("db", {PW}="hunter2hunter2")\n'
        f'DB_{PW.upper()}: str = "Winter2024prod"\n'
    )
    root = _project(tmp_path / "p", {"src/pkg/settings.py": settings})

    assert _secrets(root) == [
        ("SEC_SECRET_PATTERN", "src/pkg/settings.py", line, GUESS) for line in (1, 2, 5, 9)
    ]


@pytest.mark.parametrize(
    "expression",
    [
        '"{v}" if DEBUG else os.environ["K"]',
        'FROM_THE_ENVIRONMENT if PROD else "{v}"',
        '"{v}".encode()',
        'SecretStr("{v}")',
    ],
)
def test_a_literal_in_a_conditional_or_a_call_on_it_is_still_a_value(
    tmp_path: Path, expression: str
) -> None:
    root = _project(
        tmp_path / "p", {"src/app/settings.py": f"{PW} = {expression.format(v='hunter2hunter2')}\n"}
    )

    assert _secrets(root) == [("SEC_SECRET_PATTERN", "src/app/settings.py", 1, GUESS)]


def test_a_lane_with_a_literal_in_the_source_fails_and_attack_reads_no_ship(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path / "p", {"src/pkg/settings.py": f'API_{TOKEN.upper()} = "{_token(24)}"\n'}
    )

    record = _lane(root, tmp_path)

    assert record["status"] == lane.FAILED
    [finding] = [f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_PATTERN"]
    assert (finding["severity"], finding["location"]) == (
        "blocker",
        {"file": "src/pkg/settings.py", "line": 1},
    )
    out = tmp_path / "attack.json"
    rc = attack.main(["--root", str(root), "--lane", "code_security", "--format", "json",
                      "--out", str(out)])  # fmt: skip
    assert (rc, json.loads(out.read_text(encoding="utf-8"))["decision"]) == (2, "NO_SHIP")


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        # Unquoted values: how these files hold secrets. They read as they always did.
        ("deploy/.env", f"DB_{PW.upper()}=Zq8vN3xWp4L7Rk2\n"),
        ("deploy/prod.env", f"DB_{PW.upper()}=Zq8vN3xWp4L7Rk2\n"),
        ("config.yaml", f"db:\n  {PW}: s3cretPassw0rd99\n"),
        ("run.sh", f"export API_{TOKEN.upper()}=abcd1234efgh5678\n"),
        ("setup.cfg", f"[db]\n{PW} = hunter2hunter2\n"),
        ("docs/notes.txt", f"{API_KEY}: abcd1234efgh5678\n"),
    ],
)
def test_other_file_types_read_unquoted_values_as_before(
    tmp_path: Path, rel: str, text: str
) -> None:
    root = _project(tmp_path / "p", {rel: text})

    found = _secrets(root)

    line = len(text.splitlines())
    message = API_KEY_GUESS if API_KEY in text else GUESS
    assert found == [("SEC_SECRET_PATTERN", rel, line, message)]


def test_a_random_token_in_a_docstring_or_a_comment_is_counted(tmp_path: Path) -> None:
    source = (
        '"""Settings.\n\n'
        f"Example: {API_KEY}: {_token(24, seed='doc')}\n"
        '"""\n'
        f"# {API_KEY}: {_token(24, seed='comment')}\n"
        "VALUE = 1\n"
    )
    root = _project(tmp_path / "p", {"src/app/settings.py": source})

    assert _secrets(root) == [
        ("SEC_SECRET_PATTERN", "src/app/settings.py", 3, API_KEY_GUESS),
        ("SEC_SECRET_PATTERN", "src/app/settings.py", 5, API_KEY_GUESS),
    ]


def test_a_value_with_a_digit_inside_another_string_is_counted(tmp_path: Path) -> None:
    # A configuration template held in a Python string: the value is short but has a digit.
    source = f'DEFAULT_INI = "[db] {PW} = Winter2024prod"\n'
    root = _project(tmp_path / "p", {"src/app/defaults.py": source})

    assert _secrets(root) == [("SEC_SECRET_PATTERN", "src/app/defaults.py", 1, GUESS)]


def test_a_word_in_a_comment_or_a_string_is_not_a_credential(tmp_path: Path) -> None:
    source = (
        f"# {PW} = get_{PW}_from_vault()\n"
        f'HELP = "{PW}: Annotated text for the prompt"\n'
        f'"""The {TOKEN}: supersecretvalue is read from the environment."""\n'
    )
    root = _project(tmp_path / "p", {"src/app/help.py": source})

    assert _secrets(root) == []


def test_an_example_value_with_a_digit_in_a_docstring_is_not_a_credential(tmp_path: Path) -> None:
    # A docstring documents, and its examples are made up: there only a random-looking value
    # counts. A comment or another string also keeps a value with a digit.
    source = (
        "def connect(host):\n"
        '    """Connect to the database.\n\n'
        f"    Example: connect(host, {PW}=hunter2hunter2)\n"
        '    """\n'
        "    return host\n"
    )
    root = _project(tmp_path / "p", {"src/app/db.py": source})

    assert security_gate._scan_text_patterns("src/app/db.py", source) != []
    assert _secrets(root) == []


def test_a_file_that_does_not_parse_keeps_its_quoted_values_and_says_it_was_not_read(
    tmp_path: Path,
) -> None:
    source = (
        'print "Python 2"\n'
        f'{PW} = "hunter2hunter2"\n'
        f"{TOKEN} = get_{TOKEN}()\n"
        f"# {API_KEY}: {_token(24, seed='py2')}\n"
        "eval(raw_input())\n"
    )
    root = _project(tmp_path / "p", {"src/legacy/old.py": source})

    hits = security_gate.scan_repo(root)

    assert [(h.rule_id, h.line, h.severity, h.counted) for h in hits] == [
        ("SEC_FILE_NOT_PARSED", 1, "info", False),
        ("SEC_SECRET_PATTERN", 2, "error", True),
        ("SEC_SECRET_PATTERN", 4, "error", True),
    ]
    assert "does not parse" in hits[0].message
    assert "Python 3." in hits[0].suggestion


def test_the_parsers_message_is_written_in_ascii(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/a.py": "NAME = 1 \u2192 2\n"})

    [hit] = security_gate.scan_repo(root)

    assert hit.rule_id == "SEC_FILE_NOT_PARSED"
    assert hit.message.isascii(), hit.message


def test_a_file_that_is_not_utf8_is_listed_as_not_read(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/legacy/latin.py": b"# coding: latin-1\nNAME = '\xe9'\n"})

    hits = security_gate.scan_repo(root)

    assert [(h.rule_id, h.path, h.severity, h.counted) for h in hits] == [
        ("SEC_FILE_NOT_PARSED", "src/legacy/latin.py", "info", False)
    ]
    assert "not UTF-8" in hits[0].message


def test_a_file_that_does_not_parse_is_one_minor_finding_and_fails_nothing(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path / "p",
        {"templates/{{name}}/app.py": "{% if x %}\nimport os\n", "lib/b.py": "def (:\n"},
    )

    record = _lane(root, tmp_path)

    assert record["status"] == lane.PASSED
    [finding] = record["findings"]
    assert (finding["rule_id"], finding["severity"]) == ("security.SEC_FILE_NOT_PARSED", "minor")
    assert finding["message"].startswith("2 info-level findings")
    assert security_gate.main(["scan", "--root", str(root), "--fail-on", "low"]) == 0


# --- the new guesses are today's guesses, fewer -------------------------------------------------

CORPUS_SHAPES = {
    "src/a/auth.py": REQUESTS_SHAPES,
    "src/a/digest.py": HTTPX_SHAPES,
    "src/a/params.py": TYPER_SHAPES,
    "tests/test_prompt.py": TYPER_TEST,
    "src/a/settings.py": (
        f'API_{TOKEN.upper()} = "{_token(24)}"\n{PW} = "changeme1234"\n'
        f'# {API_KEY}: {_token(24, seed="c")}\nX = "[db] {PW} = Winter2024prod"\n'
    ),
    "src/a/legacy.py": f'print "x"\n{PW} = "hunter2hunter2"\n{TOKEN} = get_{TOKEN}()\n',
    "docs/auth.md": f"```python\nself.access_{TOKEN} = access_{TOKEN}\n```\n"
    f"$ export API_{TOKEN.upper()}=abcd1234efgh5678\n",
    "deploy/.env": f"DB_{PW.upper()}=Zq8vN3xWp4L7Rk2\n",
    "config.yaml": f"{PW}: s3cretPassw0rd99\n",
    "run.sh": f"export API_{TOKEN.upper()}=abcd1234efgh5678\n",
}


def test_the_guesses_are_a_subset_of_what_the_line_reading_found(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", CORPUS_SHAPES)
    before = {
        (rel, hit.line, hit.message)
        for rel, text in CORPUS_SHAPES.items()
        for hit in security_gate._scan_text_patterns(rel, text)
        if hit.message in {GUESS, API_KEY_GUESS}
    }

    after = {
        (path, line, message)
        for _rule, path, line, message in _secrets(root)
        if message in {GUESS, API_KEY_GUESS}
    }

    assert after < before
    # What stays: the literals, the random comment, the digit in a string, the quoted literal of
    # the file that does not parse, the console line in the docs and the three config files.
    assert after == {
        ("src/a/settings.py", 1, GUESS),
        ("src/a/settings.py", 2, GUESS),
        ("src/a/settings.py", 3, API_KEY_GUESS),
        ("src/a/settings.py", 4, GUESS),
        ("src/a/legacy.py", 2, GUESS),
        ("docs/auth.md", 4, GUESS),
        ("deploy/.env", 1, GUESS),
        ("config.yaml", 1, GUESS),
        ("run.sh", 1, GUESS),
    }


def test_the_controls_catch_a_reader_that_takes_a_name_for_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", {"src/pkg/auth.py": REQUESTS_SHAPES})
    real = credential_values.literal_text

    def takes_names(node: ast.AST) -> str | None:
        return node.id if isinstance(node, ast.Name) else real(node)

    monkeypatch.setattr(credential_values, "literal_text", takes_names)

    # The mutant reads `self.password = password` as a literal: the negative control sees it.
    assert ("SEC_SECRET_PATTERN", "src/pkg/auth.py", 10, GUESS) in _secrets(root)


def test_the_controls_catch_a_scan_that_stops_guessing_in_configuration_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("deploy/.env", "config.yaml", "run.sh")
    root = _project(tmp_path / "p", {name: CORPUS_SHAPES[name] for name in names})
    assert [hit[1] for hit in _secrets(root)] == ["config.yaml", "deploy/.env", "run.sh"]
    real = security_gate._should_scan_file

    def skips_configuration(path: Path) -> bool:
        return real(path) and path.suffix not in {".env", ".yaml", ".sh"} and path.name != ".env"

    monkeypatch.setattr(security_gate, "_should_scan_file", skips_configuration)

    # The unquoted values drop with the guess: the positive controls see the loss.
    assert _secrets(root) == []


# --- a credential-named variable bound to a random-looking literal ------------------------------


def test_a_random_secret_key_in_settings_is_a_credential_and_attack_reads_no_ship(
    tmp_path: Path,
) -> None:
    # SHIP on main since Q5: the guess never read SECRET_KEY, and the entropy guess is minor.
    root = _project(tmp_path / "p", {"app/settings.py": f'SECRET_KEY = "{_token(32)}"\n'})

    found = _secrets(root)

    assert found == [
        (
            "SEC_SECRET_PATTERN",
            "app/settings.py",
            1,
            "Potential hardcoded credential: a random-looking value bound to SECRET_KEY",
        )
    ]
    out = tmp_path / "attack.json"
    rc = attack.main(["--root", str(root), "--lane", "code_security", "--format", "json",
                      "--out", str(out)])  # fmt: skip
    assert (rc, json.loads(out.read_text(encoding="utf-8"))["decision"]) == (2, "NO_SHIP")


@pytest.mark.parametrize(
    ("rel", "text", "name", "line"),
    [
        ("app/settings.py", f'SECRET_KEY = "django-insecure-{_token(50, DJANGO)}"\n',
         "SECRET_KEY", 1),
        ("app/settings.py", f'SECRET_KEY = os.environ.get("K", "{_token(40)}")\n',
         "SECRET_KEY", 1),
        ("app/factory.py", f'app.config["SECRET_KEY"] = "{_token(32)}"\n', "SECRET_KEY", 1),
        ("app/keys.py", f'PRIVATE_KEY_PEM_B64 = "{_token(40)}"\n', "PRIVATE_KEY_PEM_B64", 1),
        ("app/aws.py", f'client(\n    access_key="{_token(40)}",\n)\n', "access_key", 2),
        ("app/oauth.py", f'CLIENT_{SECRET.upper()}: str = "{_token(40)}"\n', "CLIENT_SECRET", 1),
        ("app/db.py", f'def connect(passwd="{_token(20)}"): ...\n', "passwd", 1),
        ("app/jwt.py", f'JWT_{SECRET.upper()}_KEY = b"{_token(32)}"\n', "JWT_SECRET_KEY", 1),
        ("app/pair.py", f'client_id, client_{SECRET} = "app", "{_token(40)}"\n',
         "client_secret", 1),
        ("config.yaml", f"oauth:\n  signing_{SECRET}_key: {_token(40)}\n", "signing_secret_key",
         2),
        (".env", f'SECRET_KEY="{_token(32)}"\n', "SECRET_KEY", 1),
        ("deploy/app.env", f"export PRIVATE_KEY={_token(32)}\n", "PRIVATE_KEY", 1),
        ("config.toml", f'[auth]\nsecret_key = "{_token(32)}"\n', "secret_key", 2),
        ("setup.cfg", f"[auth]\nprivate_key = {_token(32, HEX)}\n", "private_key", 2),
        ("config.json", f'{{\n  "client_{SECRET}": "{_token(40)}"\n}}\n', "client_secret", 2),
        ("deploy.ini", f"[db]\npwd = {_token(24)}\n", "pwd", 2),
        # The literal behind `or`, a conditional, a lookup's default or a call on it.
        ("app/settings.py", f'SECRET_KEY = os.environ.get("K") or "{_token(32)}"\n', "SECRET_KEY", 1),
        ("app/settings.py", f'SECRET_KEY = "{_token(32)}" if DEBUG else os.environ["K"]\n',
         "SECRET_KEY", 1),
        ("app/settings.py", f'SECRET_KEY = os.getenv("K", default="{_token(32)}")\n', "SECRET_KEY", 1),
        ("app/settings.py", f'SECRET_KEY = "{_token(32)}".encode()\n', "SECRET_KEY", 1),
        ("app/models.py", f'GITHUB_{TOKEN.upper()}_V2: SecretStr = SecretStr("{_token(40)}")\n',
         "GITHUB_TOKEN_V2", 1),
        ("app/conf.py", f'CONFIG = {{\n    "SECRET_KEY": "{_token(32)}",\n}}\n', "SECRET_KEY", 2),
        ("web/config.json", f'{{"apiKey": "{_token(32)}"}}\n', "apiKey", 1),
        ("deploy/db.env", f"DB_PASS={_token(24)}\n", "DB_PASS", 1),
        ("manage.py", f'os.environ.setdefault("DJANGO_SECRET_KEY", "{_token(50, DJANGO)}")\n',
         "DJANGO_SECRET_KEY", 1),
        # A keyword of a decorator, which sits above the line its function or class starts on.
        ("app/routes.py", f'@app.route("/", secret_key="{_token(32)}")\ndef index():\n    pass\n',
         "secret_key", 1),
        ("app/client.py",
         f'@configure(\n    private_key="{_token(40)}",\n)\nclass Client:\n    pass\n',
         "private_key", 2),
    ],
)  # fmt: skip
def test_a_random_literal_bound_to_a_credential_named_variable_is_counted(
    tmp_path: Path, rel: str, text: str, name: str, line: int
) -> None:
    root = _project(tmp_path / "p", {rel: text})

    found = [hit for hit in _secrets(root) if hit[0] == "SEC_SECRET_PATTERN"]

    message = f"Potential hardcoded credential: a random-looking value bound to {name}"
    assert found == [("SEC_SECRET_PATTERN", rel, line, message)]


@pytest.mark.parametrize(
    "text",
    [
        'SECRET_KEY = os.environ["SECRET_KEY"]\n',
        'SECRET_KEY = os.environ.get("SECRET_KEY")\n',
        'SECRET_KEY = os.getenv("SECRET_KEY", "change-me-in-production")\n',
        'SECRET_KEY_NAME = "SECRET_KEY"\n',
        'SECRET_KEY = "change-me-in-production"\n',
        'SECRET_KEY = "not-a-real-key"\n',
        f'{TOKEN.upper()}_URL = "https://oauth2.example2.com/{TOKEN}"\n',
        f'{SECRET.upper()}_FILE = "/run/secrets/app_{SECRET}_2"\n',
        f'{TOKEN.upper()}_SERIALIZER = "myapp.serializers.{TOKEN.title()}Serializer2"\n',
        f'{PW.upper()}_RESET_TEMPLATE = "templates/emails/reset2.html"\n',
        f'{TOKEN.upper()}_PATTERN = r"[A-Za-z0-9]{{32,}}"\n',
        f'{TOKEN}_type = "Bearer"\n',
        f'max_{TOKEN}s = "{_token(20)}"\n',
        f'{TOKEN}izer = "{_token(20)}"\n',
        f'SECRET_KEY = "{_token(12)}"\n',
        f'bypass_cache = "{_token(20)}"\n',
        # Words in CamelCase, not a key: a message id bound to a name with `password` in it.
        f'{PW}_reset_done = "ResetPasswordConfirmationMessage2"\n',
        # A path or a dotted name, not a key, under a name that names no file or class.
        f'{SECRET.upper()}_KEY = "/run/{SECRET}s/app_{SECRET}_2"\n',
        f'{TOKEN.upper()}_STORE = "myapp.auth.{TOKEN.title()}Backend2"\n',
        'PRIVATE_KEY = "/etc/ssl/private/server-2024.key"\n',
        # A dotted path whose class name is long words in CamelCase, which read random alone.
        f'{TOKEN.upper()}_AUTH = "rest_framework.authentication.{TOKEN.title()}AuthWithExpiry"\n',
        f'{TOKEN.upper()}_AUTH = "myapp.auth.HTTP{TOKEN.title()}Authentication"\n',
        f'{TOKEN.upper()}_GETTER = "myapp.auth.get{TOKEN.title()}FromRequestHeader"\n',
        f'{TOKEN.upper()}_AUTH = "myapp.auth.HTTP{TOKEN.title()}AuthenticationWithRefreshBackend"\n',
        f'{TOKEN.upper()}_LOADER = "app.load_{TOKEN}_from_env.LoadFromTheEnvironmentOrFromTheVault"\n',
        # A word-like default of a settings lookup.
        'SECRET_KEY = config("SECRET_KEY", default="change-me-in-production")\n',
        'SECRET_KEY = env.str("SECRET_KEY", default="")\n',
        f'{SECRET}_key: str = Field(default="change-me-in-production")\n',
        # A name that describes the credential, bound to a random-looking value.
        f'{SECRET.upper()}_KEY_ID = "{uuid.UUID(int=random.Random(7).getrandbits(128))}"\n',
        f'{TOKEN.upper()}_HASH = "{_token(64, HEX)}"\n',
        # The alphabet a generator draws passwords or tokens from.
        f'{PW.upper()}_CHARS = "{BASE62}"\n',
        f'{TOKEN.upper()}_ALPHABET = "{string.ascii_lowercase + string.digits}"\n',
    ],
)
def test_a_lookup_a_name_or_a_word_like_value_is_not_a_credential(
    tmp_path: Path, text: str
) -> None:
    root = _project(tmp_path / "p", {"app/settings.py": text})

    assert _secrets(root) == []


@pytest.mark.parametrize("alphabet", ["base62", "base64url", "base64"])
@pytest.mark.parametrize("length", [20, 24, 32, 40, 64])
def test_random_tokens_read_as_secrets_not_as_words_or_paths(alphabet: str, length: int) -> None:
    """1,000 seeded tokens per alphabet and length. Standard base64 holds `/`, so the pieces
    between its slashes must not read as a path. (Over 10,000 tokens, about 6 standard base64
    tokens read as a path at 16 characters, 2 at 20 and none at 32.)"""

    alphabets = {"base62": BASE62, "base64url": BASE62 + "-_", "base64": BASE62 + "+/"}
    rng = random.Random(f"secret-literal:{alphabet}:{length}")
    tokens = ["".join(rng.choice(alphabets[alphabet]) for _ in range(length)) for _ in range(1000)]

    assert [t for t in tokens if not credential_values.secret_literal(t)] == []


@pytest.mark.parametrize(
    "name",
    ["SECRET_KEY", f"client_{SECRET}", "private_key", "access_key", f"auth_{TOKEN}", "passwd",
     "pwd", "DB_PASS", "dbPass", "SMTP_PW", "apiKey", f"GITHUB_{TOKEN.upper()}",
     f"AWS_{SECRET.upper()}_ACCESS_KEY", "JWT_SECRET_KEY", "signingSecretKey"],
)  # fmt: skip
def test_a_credential_name_is_read_and_its_file_is_not_skipped(name: str) -> None:
    # A file is read for bindings only when its text holds a hint of a credential name: every
    # name the rule reads must be one, or its file would be skipped unread.
    assert credential_values.credential_name(name)
    assert credential_values.hinted(f"{name} = 1")
    assert credential_values.hinted(f'config = {{"{name}": 1}}')


def test_word_like_values_in_configuration_are_not_new_credentials(tmp_path: Path) -> None:
    files = {
        "config.yaml": "secret_key: change-me\nprivate_key_path: /etc/app/key.pem\n",
        ".env": f"{SECRET.upper()}_KEY=change-me-please\n",
        "config.json": '{\n  "secret_key": "",\n  "token_url": "https://example.com/token2"\n}\n',
    }
    root = _project(tmp_path / "p", files)

    assert _secrets(root) == []


def test_a_random_django_key_in_test_settings_is_counted_with_a_fix_for_tests(
    tmp_path: Path,
) -> None:
    # Policy (2026-12-17): sdetkit cannot tell a dummy random key from a leaked real one, so a
    # random-looking credential in a test directory is counted; the fix says how to keep it.
    root = _project(
        tmp_path / "p",
        {
            "tests/settings.py": f'SECRET_KEY = "django-insecure-{_token(50, DJANGO)}"\n',
            "tests/test_views.py": "def test_view():\n    pass\n",
        },
    )

    [hit] = [h for h in security_gate.scan_repo(root) if h.rule_id == "SEC_SECRET_PATTERN"]
    record = _lane(root, tmp_path)

    assert (hit.path, hit.severity, hit.counted) == ("tests/settings.py", "error", True)
    assert hit.suggestion == security_gate.RANDOM_IN_TESTS_FIX
    [finding] = [f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_PATTERN"]
    assert finding["severity"] == "blocker"
    assert finding["fix"] == security_gate.RANDOM_IN_TESTS_FIX
    assert "word-like dummy" in finding["fix"]
    assert "allow-security SEC_SECRET_PATTERN" in finding["fix"]
    assert record["status"] == lane.FAILED


def test_the_finding_names_the_variable_and_never_prints_the_value(tmp_path: Path) -> None:
    value = _token(32)
    root = _project(tmp_path / "p", {"app/settings.py": f'SECRET_KEY = "{value}"\n'})

    hits = security_gate.scan_repo(root)
    record = _lane(root, tmp_path)

    assert all(value not in json.dumps(security_gate.asdict(hit)) for hit in hits)
    assert value not in json.dumps(record)


def test_a_line_the_guess_already_reads_is_reported_once(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"app/settings.py": f'API_{TOKEN.upper()} = "{_token(32)}"\n'})

    assert _secrets(root) == [("SEC_SECRET_PATTERN", "app/settings.py", 1, GUESS)]


def test_an_allow_comment_still_covers_a_random_secret_key(tmp_path: Path) -> None:
    source = f'SECRET_KEY = "{_token(32)}"  # sdetkit: allow-security SEC_SECRET_PATTERN\n'
    root = _project(tmp_path / "p", {"app/settings.py": source})

    assert _secrets(root) == []


def test_a_uuid_secret_reads_random(tmp_path: Path) -> None:
    key = str(uuid.UUID(int=random.Random(5).getrandbits(128), version=4))
    root = _project(tmp_path / "p", {"app/heroku.py": f'HEROKU_SECRET_KEY = "{key}"\n'})

    assert [hit[0] for hit in _secrets(root)] == ["SEC_SECRET_PATTERN"]


# --- the settings shapes a random key hides behind, and what is no credential -------------------


@pytest.mark.parametrize(
    ("text", "name", "line"),
    [
        # python-decouple and django-environ: the default is used when the environment has none.
        (f'SECRET_KEY = config("SECRET_KEY", default="{_token(50, DJANGO)}")\n', "SECRET_KEY", 1),
        (f'SECRET_KEY = env("DJANGO_SECRET_KEY", default="{_token(50, DJANGO)}")\n',
         "SECRET_KEY", 1),
        (f'SECRET_KEY = env.str("SECRET_KEY", default="{_token(40)}")\n', "SECRET_KEY", 1),
        # pydantic: Field's default, by keyword or as its first argument.
        (f'class Settings(BaseSettings):\n    {SECRET}_key: str = Field(default="{_token(40)}")\n',
         f"{SECRET}_key", 2),
        (f'class Settings(BaseSettings):\n    {SECRET}_key: str = Field("{_token(40)}", alias="K")\n',
         f"{SECRET}_key", 2),
        # A Vault token: a short prefix and a dot before the random part.
        (f'VAULT_{TOKEN.upper()} = "hvs.CAES{_token(86)}"\n', f"VAULT_{TOKEN.upper()}", 1),
    ],
    ids=["decouple", "environ", "environ-str", "pydantic-default", "pydantic-first", "vault"],
)  # fmt: skip
def test_a_random_default_or_a_prefixed_token_in_the_settings_is_counted(
    tmp_path: Path, text: str, name: str, line: int
) -> None:
    # Each read SHIP: the lookup was not one of get/getenv/setdefault, or the dot made the
    # token read as a dotted name.
    root = _project(tmp_path / "p", {"app/settings.py": text})

    found = [hit for hit in _secrets(root) if hit[0] == "SEC_SECRET_PATTERN"]

    message = f"Potential hardcoded credential: a random-looking value bound to {name}"
    assert found == [("SEC_SECRET_PATTERN", "app/settings.py", line, message)]


@pytest.mark.parametrize("alphabet", ["base62", "base64url", "lowercase"])
@pytest.mark.parametrize("shape", ["vault-service", "vault-batch", "terraform-cloud"])
def test_a_random_token_after_a_word_and_a_dot_reads_as_a_secret(shape: str, alphabet: str) -> None:
    """1,000 seeded tokens per shape and alphabet. A dotted name is words; the random part of
    `hvs.<random>` is none, whatever letter it starts with."""

    chars = {"base62": BASE62, "base64url": BASE62 + "-_",
             "lowercase": string.ascii_lowercase + string.digits}[alphabet]  # fmt: skip
    rng = random.Random(f"dotted:{shape}:{alphabet}")

    def part(length: int) -> str:
        return "".join(rng.choice(chars) for _ in range(length))

    make = {
        "vault-service": lambda: f"hvs.{part(91)}",
        "vault-batch": lambda: f"hvb.{part(138)}",
        "terraform-cloud": lambda: f"{part(14)}.atlasv1.{part(67)}",
    }[shape]
    tokens = [make() for _ in range(1000)]

    assert [t for t in tokens if not credential_values.secret_literal(t)] == []


def test_a_long_class_or_function_name_in_a_dotted_name_is_a_name() -> None:
    # Names of 40 or more characters, as real code writes them: CamelCase with acronyms (one
    # with a digit), snake_case mixed with CamelCase, and short words.
    # Assemble realistic class identifiers from their words, preserving
    # the placement of acronyms and digits within each identifier.
    classes = [
        "HTTP Token Authentication With Refresh Backend",
        "Load Credentials From Environment Or Secrets Manager V2",
        "S3 Bucket Credentials Provider With Automatic Refresh",
        "Not Running In The Console Or In TTY Exception Handler",
    ]
    names = ["".join(words.split()) for words in classes]
    names.extend(
        [
            "test_loadTestsFromNames__relative_testmethod",
            "visit_SimpleStatementSuite_leading_whitespace",
        ]
    )

    assert len(set(names)) == 6
    assert all(name.isidentifier() and len(name) >= 40 for name in names)
    qualified = [f"myapp.auth.{name}" for name in names]
    assert all(credential_values.looks_random(name) for name in qualified)
    assert [name for name in qualified if credential_values.secret_literal(name)] == []


def test_django_secret_keys_read_as_secrets() -> None:
    # Django's alphabet holds `$`, the separator of a password hash: a key is still a key.
    rng = random.Random("django-keys")
    keys = ["".join(rng.choice(DJANGO) for _ in range(50)) for _ in range(1000)]
    keys += [f"django-insecure-{key}" for key in keys[:100]]
    # A key that starts as a hash does, `$6$` or `md5$`: its other characters are no hash's.
    keys += [
        f"{start}{key[len(start) :]}" for start in ("$6$", "$1$", "md5$") for key in keys[:100]
    ]

    assert [k for k in keys if not credential_values.secret_literal(k)] == []


def _password_hashes() -> dict[str, str]:
    """A password hash in each format a project's fixtures hold, assembled at run time."""

    crypt64 = BASE62 + "./"
    salt, digest = _token(22, seed="salt"), _token(43, seed="digest")
    return {
        "django pbkdf2": f"pbkdf2_sha256$870000${salt}${digest}=",
        "django argon2": f"argon2$argon2id$v=19$m=102400,t=2,p=8${salt}${digest}",
        "django bcrypt": f"bcrypt_sha256$$2b$12${_token(53, crypt64)}",
        "werkzeug pbkdf2": f"pbkdf2:sha256:600000${salt[:16]}${_token(64, HEX)}",
        "werkzeug scrypt": f"scrypt:32768:8:1${salt[:16]}${_token(128, HEX)}",
        "bcrypt": f"$2b$12${_token(53, crypt64)}",
        "sha512-crypt": f"$6$rounds=5000${salt[:16]}${_token(86, crypt64)}",
        "argon2": f"$argon2id$v=19$m=65536,t=3,p=4${salt}${digest}",
    }


@pytest.mark.parametrize("kind", sorted(_password_hashes()))
def test_a_password_hash_in_a_fixture_is_not_a_credential(tmp_path: Path, kind: str) -> None:
    # Django's dumpdata writes each user's hash: a fixture of users read NO_SHIP. A hash does
    # not log in; the password it was made from is not in the file.
    value = _password_hashes()[kind]
    files = {
        "tests/test_users.py": "def test_users():\n    pass\n",
        "tests/fixtures/users.json": (
            '[{"model": "auth.user", "pk": 1,\n'
            f'  "fields": {{"username": "admin", "{PW}": "{value}"}}}}]\n'
        ),
        "app/fixtures/users.json": f'[{{"fields": {{"{PW}": "{value}"}}}}]\n',
        "app/seed.py": f'ADMIN = {{"username": "admin", "{PW}": "{value}"}}\n',
    }
    root = _project(tmp_path / "p", files)

    assert _secrets(root) == []


@pytest.mark.parametrize(
    "text",
    [
        f'{{"Items": [], "Next{TOKEN.title()}": "{_token(40)}"}}\n',
        f'{{"items": [], "nextPage{TOKEN.title()}": "{_token(40)}"}}\n',
        f'{{"continuation{TOKEN.title()}": "{_token(40)}"}}\n',
        f'{{"resume{TOKEN.title()}": "{_token(40)}"}}\n',
        f'{{"csrfmiddleware{TOKEN}": "{_token(64)}"}}\n',
        f'{{"XSRF-{TOKEN.upper()}": "{_token(40)}"}}\n',
    ],
    ids=["aws", "google", "continuation", "resume", "django-csrf", "xsrf"],
)
def test_a_page_cursor_or_an_anti_forgery_token_in_a_fixture_is_not_a_credential(
    tmp_path: Path, text: str
) -> None:
    # Recorded API responses page with an opaque random cursor (AWS NextToken, Google's
    # nextPageToken), and recorded forms carry a CSRF token: neither logs anyone in.
    root = _project(
        tmp_path / "p",
        {"tests/test_api.py": "def test_api():\n    pass\n", "tests/fixtures/page.json": text},
    )

    assert _secrets(root) == []


@pytest.mark.parametrize(
    "name",
    [f"PAGE_{TOKEN.upper()}", f"PAGE_ACCESS_{TOKEN.upper()}", f"NEXT_PUBLIC_API_{TOKEN.upper()}",
     f"WTF_CSRF_{SECRET.upper()}_KEY", f"next_page_{SECRET}"],
)  # fmt: skip
def test_a_token_named_next_to_page_or_csrf_words_is_still_a_credential(
    tmp_path: Path, name: str
) -> None:
    # Only a cursor or an anti-forgery token is left out: a page access token and a CSRF
    # signing key are credentials.
    root = _project(tmp_path / "p", {"app/settings.py": f'{name} = "{_token(40)}"\n'})

    assert [hit[0] for hit in _secrets(root)] == ["SEC_SECRET_PATTERN"]


def test_a_long_run_of_digits_is_read_in_linear_time() -> None:
    # Nested quantifiers over digits backtracked exponentially: a 30-digit run in a value bound
    # to a credential name took half a minute, and each two more digits four times as long.
    values = ["a1/" + "1" * 26 + "!", "1" * 30 + "a!"]

    start = time.perf_counter()
    for value in values:
        credential_values.secret_literal(value)

    assert time.perf_counter() - start < 1.0


def test_a_file_with_a_byte_order_mark_is_read_by_every_rule(tmp_path: Path) -> None:
    # Python runs a UTF-8 file that starts with a byte order mark (editors on Windows write
    # one), but ast.parse() of the decoded text refused it: no code rule read the file, and the
    # scan said it did not parse.
    source = f'\ufeffimport os\nSECRET_KEY = "{_token(32)}"\neval(os.environ["EXPRESSION"])\n'
    root = _project(tmp_path / "p", {"app/settings.py": source})

    hits = {(h.rule_id, h.line) for h in security_gate.scan_repo(root)}

    assert ("SEC_SECRET_PATTERN", 2) in hits
    assert ("SEC_DANGEROUS_EVAL", 3) in hits
    assert not [rule for rule, _line in hits if rule == "SEC_FILE_NOT_PARSED"]


@pytest.mark.parametrize(
    ("before", "line"),
    [("DEBUG = False\n\x0c\n", 4), ("DEBUG = False\n\x0c", 3), ("X = 1  # \x0b\n", 3)],
    ids=["form-feed-line", "form-feed-before-the-name", "vertical-tab-in-a-comment"],
)
def test_a_random_key_after_a_form_feed_is_a_credential_on_the_line_the_scan_counts(
    tmp_path: Path, before: str, line: int
) -> None:
    # Python reads a form feed as whitespace; str.splitlines(), which numbers the scan's lines,
    # as a line break. The file's guesses are read as text, and its bindings were not read at
    # all: a random SECRET_KEY after a form feed read SHIP.
    source = f'{before}SECRET_KEY = "{_token(32)}"\n'
    root = _project(tmp_path / "p", {"app/settings.py": source})

    found = [hit for hit in _secrets(root) if hit[0] == "SEC_SECRET_PATTERN"]

    message = "Potential hardcoded credential: a random-looking value bound to SECRET_KEY"
    assert found == [("SEC_SECRET_PATTERN", "app/settings.py", line, message)]
    assert source.splitlines()[line - 1].startswith("SECRET_KEY")
