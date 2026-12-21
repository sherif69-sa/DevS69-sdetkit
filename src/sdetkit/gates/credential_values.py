"""What a credential value looks like, and where code and configuration bind a name to one.

The security scan finds credentials two ways. A fixed shape (an AWS key, a GitHub token, a PEM
private key) is a key wherever it is. A name (`password = ...`, `API_TOKEN=...`) is a guess,
and this module reads what the guess found:

- In Python (a .py file, or a python block of a Markdown file) a name is bound to a value by an
  assignment, an annotated assignment with a value, a keyword argument or a parameter default.
  Only a string literal is a value there: a name, a call, an attribute, a subscript or a bare
  annotation is read when the program runs. In a comment or another string, the text after the
  name is a value when it holds a digit or looks random; in a docstring, when it looks random.
- In configuration (.env, .yaml, .toml, .ini, .cfg, .json) a key-value line binds its key, and
  every other text file is read line by line, as before: unquoted values are how a .env file,
  a shell script or YAML holds a secret.
- A value looks random when a machine made it (see looks_random): a person's made-up password
  (`password123`, `CircleOfLife`) does not.
- Docs (docs_location) and tests (security_gate's TestDirectories) are where values are made
  up, never a named env file (env_file).

Nothing here runs the code it reads: Python is parsed with `ast` and `tokenize`.
"""

from __future__ import annotations

import ast
import bisect
import io
import os
import re
import tokenize
from collections.abc import Collection, Sequence
from dataclasses import dataclass

# --- values ---------------------------------------------------------------------------------

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HYPHENATED_HEX = re.compile(r"[0-9a-fA-F]+(?:-[0-9a-fA-F]+)+")
# A slug: lower-case letters and digits in three or more parts joined by hyphens or underscores.
_SLUG = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+){2,}")
_LETTER = re.compile(r"[A-Za-z]")
_DIGIT = re.compile(r"[0-9]")
_UPPER = re.compile(r"[A-Z]")
_LOWER = re.compile(r"[a-z]")


def _hyphenated_hex(value: str) -> bool:
    """Hex digits in hyphenated groups, 16 or more of them, with a digit and a letter."""

    return (
        _HYPHENATED_HEX.fullmatch(value) is not None
        and len(value) - value.count("-") >= 16
        and _DIGIT.search(value) is not None
        and re.search(r"[a-fA-F]", value) is not None
    )


def _word_slug(value: str) -> bool:
    """A slug of words in one case, two or more of them four letters or longer:
    `pypi-wubalubadubdub-deadbeef1234`, `test_password_123`, `TEST_PASSWORD_123`."""

    if value.upper() == value:
        value = value.lower()
    return _SLUG.fullmatch(value) is not None and (
        sum(1 for part in re.split(r"[-_]", value) if part.isalpha() and len(part) >= 4) >= 2
    )


def looks_random(value: str) -> bool:
    """Whether a value looks made by a machine, not made up by a person: one of its words (the
    parts between spaces) does.

    A uuid anywhere in a word (`sdk-<uuid>`), or hex in hyphenated groups, is random. Otherwise
    a word is random when it has 16 or more characters, a letter, and a digit or both cases: a
    random token of 16 or more base62 or base64 characters almost always has both. Shorter
    words (`password123`, `CircleOfLife`), words in one case with no digit (`secretpassword`)
    and a slug in one case with two words of four or more letters (typer's
    `pypi-...-deadbeef1234` placeholder, `test_password_123`) are word-like, and so is prose
    (`Potential hardcoded API key`).
    """

    return any(_random_word(word) for word in value.split())


def _random_word(word: str) -> bool:
    if _UUID.search(word) or _hyphenated_hex(word):
        return True
    if len(word) < 16 or not _LETTER.search(word):
        return False
    if not (_DIGIT.search(word) or (_UPPER.search(word) and _LOWER.search(word))):
        return False
    return not _word_slug(word)


# Characters no key holds: space, template and pattern syntax, quotes.
_NOT_IN_A_KEY = re.compile(r"[\s{}\[\]<>|\\`'\"]")
# A run of digits is matched whole (`(?![0-9])`): split into shorter runs every way it can be,
# a long one took the regex exponential time to give up on.
_CAPITALIZED_WORDS = re.compile(r"(?:[A-Z][a-z]{2,}|[0-9]+(?![0-9]))+")
_CAPITALIZED_WORD = re.compile(r"[A-Z][a-z]{2,}")
_VOWEL = re.compile(r"[AEIOUYaeiouy]")
# A part of a path or a dotted name: words in one case (`app_secret_2`, `reset2`, `SIGNING_KEY`)
# or capitalized words (`TokenBackend2`). The pieces between the slashes of a random base64 token
# mix the cases inside a word.
_NAME_PART = re.compile(r"[a-z0-9_\-]+|[A-Z0-9_\-]+|(?:[A-Z][a-z]+|[0-9]+(?![0-9])|[_\-])+")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LOWER_WORD = re.compile(r"[a-z][a-z0-9_]{2,}")
# A name of a dotted name this long that looks random must be made of words (_made_of_words):
# a Vault token (`hvs.` and 90 random characters) or a Terraform Cloud one (`atlasv1.` and 67)
# is a short word and a dot before random characters, and a class or a function is seldom
# named with 40 characters or more.
_LONG_NAME = 40
# The pieces of a name in snake_case or CamelCase: a word (`Token`, `get`, `Utf8`), a short
# word or a letter (`To`, `X`), an acronym (`HTTP`, `SHA256`, `V4`) and a number.
_WORD_PIECE = re.compile(r"[A-Z]?[a-z]{2,}[0-9]*")
_SHORT_PIECE = re.compile(r"[A-Z]?[a-z]?")
_ACRONYM = re.compile(r"[A-Z]{2,5}[0-9]*|[A-Z][0-9]+")
# A password hash names its algorithm before a `$`: Django's `pbkdf2_sha256$...` (what dumpdata
# writes for each user), Werkzeug's `pbkdf2:sha256:600000$...`, and the modular crypt format's
# `$2b$...` (bcrypt), `$6$...` (sha512-crypt) and `$argon2id$...`. The rest is base64, hex or
# crypt's own alphabet, with `$`, `=` and `,` between the parameters: a random Django key that
# starts as a hash does holds other symbols too (`!`, `@`, `#`, `%`).
_PASSWORD_HASH = re.compile(
    r"(?:(?:pbkdf2_sha256|pbkdf2_sha1|argon2|bcrypt_sha256|bcrypt|scrypt|sha1|md5|unsalted_sha1"
    r"|crypt|pbkdf2:sha(?:1|256|512):[0-9]+|scrypt:[0-9]+:[0-9]+:[0-9]+)\$"
    r"|\$(?:1|2[abxy]?|5|6|7|y|gy|argon2(?:i|d|id)|pbkdf2(?:-sha(?:1|256|512))?|scrypt"
    r"|sha1)\$)[./A-Za-z0-9$=,+\-]+"
)


def _capitalized_words(value: str) -> bool:
    """Capitalized words and numbers, a vowel in each word: a name or a message id
    (`ResetPasswordConfirmation2`). Random letters rarely make words."""

    return _CAPITALIZED_WORDS.fullmatch(value) is not None and all(
        _VOWEL.search(word) for word in _CAPITALIZED_WORD.findall(value)
    )


def _made_of_words(name: str) -> bool:
    """Words, short words, numbers and at most three acronyms, in snake_case or CamelCase, the
    words with a vowel holding most of the letters, as a class or a function is named
    (`HTTPTokenAuthenticationWithRefreshBackend`, `test_loadTestsFromNames__relative`).
    Random characters seldom make words: a digit inside a word (`P2m`) is none of these."""

    acronyms = in_words = letters = 0
    for segment in name.split("_"):
        for piece in _CAMEL.split(segment):
            count = sum(char.isalpha() for char in piece)
            letters += count
            if _WORD_PIECE.fullmatch(piece):
                in_words += count if _VOWEL.search(piece) else 0
            elif _ACRONYM.fullmatch(piece):
                acronyms += 1
            elif not (piece.isdigit() or _SHORT_PIECE.fullmatch(piece)):
                return False
    return letters > 0 and acronyms <= 3 and in_words >= 0.7 * letters


def _a_path_or_a_dotted_name(value: str) -> bool:
    """`/run/secrets/app_secret_2`, `templates/reset2.html`, `myapp.auth.TokenBackend2`. A long
    name of a dotted name that looks random must be made of words (see _LONG_NAME): the random
    part of a token behind a word and a dot (Vault's `hvs.<random>`) is none."""

    parts = [part for part in re.split(r"[/.]", value) if part]
    if len(parts) < 2:
        return False
    if not any(looks_random(part) for part in parts) and all(
        _NAME_PART.fullmatch(part) for part in parts
    ):
        return True
    names = value.split(".")
    return (
        "/" not in value
        and all(_IDENTIFIER.fullmatch(name) for name in names)
        and any(_LOWER_WORD.fullmatch(name) for name in names)
        and all(
            len(name) < _LONG_NAME or not looks_random(name) or _made_of_words(name)
            for name in names
        )
    )


def secret_literal(value: str) -> bool:
    """Whether a literal bound to a credential name is a credential: it looks random, it is one
    token (no space, template or pattern syntax), and it is no URL, path, dotted name or
    password hash (a hash does not log in: a fixture of users holds one per user)."""

    if "://" in value or _NOT_IN_A_KEY.search(value) or not looks_random(value):
        return False
    if _PASSWORD_HASH.fullmatch(value):
        return False
    return not (_capitalized_words(value) or _a_path_or_a_dotted_name(value))


def holds_a_digit(value: str) -> bool:
    return _DIGIT.search(value) is not None


# --- names ----------------------------------------------------------------------------------

# A name is a credential's when one of its words is (or ends in) one of _WORDS, is one of _SHORT,
# or two words in a row make one of _PAIRS: SECRET_KEY, client_secret, AUTH_TOKEN, apiKey,
# PRIVATE_KEY, passwd, DB_PASS.
_WORDS = ("token", "secret", "password", "passwd")
_SHORT = frozenset({"pwd", "pw", "pass"})
_PAIRS = ("apikey", "privatekey", "accesskey", "secretkey")
# A last word that names something about the credential, not the credential: TOKEN_URL,
# SECRET_KEY_NAME, PASSWORD_RESET_TEMPLATE, TOKEN_TYPE.
_DESCRIPTORS = frozenset(
    {
        "name", "names", "id", "ids", "url", "uri", "urls", "endpoint", "host", "path", "file",
        "filename", "dir", "type", "header", "field", "env", "var", "prefix", "suffix",
        "pattern", "regex", "template", "format", "length", "ttl", "expiry", "expires",
        "timeout", "version", "label", "hint", "help", "prompt", "message", "description",
        "hasher", "hashers", "validator", "validators", "backend", "serializer", "class",
        "model", "view", "handler", "hash", "hashes", "digest", "chars", "characters",
        "charset", "alphabet",
    }
)  # fmt: skip
# Tokens that log no one in: a page cursor (AWS's NextToken, Google's nextPageToken) and an
# anti-forgery token (Django's csrfmiddlewaretoken, XSRF-TOKEN), by the word before `token`.
_NOT_CREDENTIAL_TOKENS = frozenset({"next", "continuation", "pagination", "resume", "csrf", "xsrf"})
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_PRINTABLE_NAME = re.compile(r"[A-Za-z0-9_.\-]{1,80}")


def _words(name: str) -> list[str]:
    """`AWS_SECRET_ACCESS_KEY` -> aws, secret, access, key; `apiKey` -> api, key."""

    words: list[str] = []
    for chunk in re.split(r"[^A-Za-z0-9]+", name):
        words.extend(word.lower() for word in _CAMEL.split(chunk) if word)
    return words


def credential_name(name: str) -> bool:
    """Whether a variable, keyword or key names a credential (see _WORDS, _SHORT and _PAIRS)."""

    words = _words(name)
    if not words or words[-1] in _DESCRIPTORS or not _PRINTABLE_NAME.fullmatch(name):
        return False
    for index, word in enumerate(words):
        if word.endswith("token") and _not_a_credential_token(words, index):
            continue
        if word in _SHORT or word.endswith(_WORDS) or word.endswith(_PAIRS):
            return True
        if index + 1 < len(words) and word + words[index + 1] in _PAIRS:
            return True
    return False


def _not_a_credential_token(words: Sequence[str], index: int) -> bool:
    """Whether `words[index]`, a word ending in `token`, names a page cursor or an anti-forgery
    token (see _NOT_CREDENTIAL_TOKENS): `NextToken`, `next_page_token`, `csrfmiddlewaretoken`.
    `PAGE_TOKEN` and `page_access_token` stay credentials."""

    word = words[index]
    before = words[index - 1] if index else ""
    if word.startswith(("csrf", "xsrf")) or before in _NOT_CREDENTIAL_TOKENS:
        return True
    return before == "page" and index > 1 and words[index - 2] == "next"


# --- where values are made up ---------------------------------------------------------------

DOCS_DIRECTORIES = frozenset({"docs", "doc", "docs_src", "examples"})
DOCS_SUFFIXES = frozenset({".md", ".rst", ".adoc"})


def env_file(rel_path: str) -> bool:
    """`.env`, `.env.production`, `prod.env`: a file that holds a deployment's settings."""

    name = rel_path.rsplit("/", 1)[-1].lower()
    return name == ".env" or name.startswith(".env.") or name.endswith(".env")


def docs_location(rel_path: str) -> bool:
    """A .md, .rst or .adoc file, or a file under a docs, doc, docs_src or examples directory
    (any depth, any case)."""

    parts = rel_path.lower().split("/")
    return os.path.splitext(parts[-1])[1] in DOCS_SUFFIXES or any(
        part in DOCS_DIRECTORIES for part in parts[:-1]
    )


# --- Python ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Binding:
    """A name bound to a literal on one line: `line` counts from 1 in the file."""

    line: int
    name: str
    value: str


def literal_text(node: ast.AST) -> str | None:
    """The text of a literal value: a str or bytes constant, or one that `+` or `%` extends
    (`"abc" + suffix`). A name, call, attribute, subscript or f-string is no literal."""

    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            return node.value.decode("latin-1")
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return literal_text(node.left)
    return None


# Calls that hand back the literal they are given: `SecretStr("...")`, `bytes("...", "utf-8")`,
# and pydantic's `Field("...")`, whose first argument is the field's default.
_WRAPPERS = frozenset({"SecretStr", "SecretBytes", "Secret", "bytes", "str", "Field"})
# Lookups whose second argument is the value used when the key is missing.
_LOOKUPS = frozenset({"get", "getenv", "setdefault"})
# Calls that set a key to a value: `os.environ.setdefault("SECRET_KEY", "...")`.
_SETTERS = frozenset({"setdefault", "putenv"})


def _call_name(node: ast.Call) -> str:
    func = node.func
    return (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else ""
    )


def literals(node: ast.AST) -> list[str]:
    """The literals a value can be: the literal itself (see literal_text), either branch of a
    conditional, each operand of `or` and `and`, a literal a method is called on
    (`"...".encode()`) or a wrapper is given (`SecretStr("...")`), and the default of a lookup,
    the value used when it finds nothing: the second argument of `os.getenv(NAME, "...")` or
    `config.get(KEY, "...")`, and the `default=` of any call (python-decouple's
    `config(NAME, default="...")`, django-environ's `env.str(...)`, pydantic's `Field(...)`)."""

    if isinstance(node, ast.IfExp):
        return [*literals(node.body), *literals(node.orelse)]
    if isinstance(node, ast.BoolOp):
        return [text for value in node.values for text in literals(value)]
    text = literal_text(node)
    if text is not None:
        return [text]
    if not isinstance(node, ast.Call):
        return []
    name = _call_name(node)
    if isinstance(node.func, ast.Attribute) and literal_text(node.func.value) is not None:
        return literals(node.func.value)  # "...".encode(), "...".strip()
    values = [kw.value for kw in node.keywords if kw.arg == "default"]
    if name in _WRAPPERS and node.args:
        values.insert(0, node.args[0])
    elif name in _LOOKUPS:
        values[:0] = node.args[1:2]
    return [text for value in values for text in literals(value)]


def _target_name(target: ast.AST) -> str | None:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    if (
        isinstance(target, ast.Subscript)
        and isinstance(target.slice, ast.Constant)
        and isinstance(target.slice.value, str)
    ):
        return target.slice.value  # app.config["SECRET_KEY"] = ...
    return None


def _bound(name: str | None, value: ast.AST, line: int) -> list[Binding]:
    return [] if name is None else [Binding(line, name, text) for text in literals(value)]


def _pairs(target: ast.AST, value: ast.AST) -> list[Binding]:
    if isinstance(target, (ast.Tuple, ast.List)):
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts):
            return [b for t, v in zip(target.elts, value.elts, strict=True) for b in _pairs(t, v)]
        return []
    return _bound(_target_name(target), value, getattr(target, "lineno", 0))


def _nodes(tree: ast.AST, rows: Collection[int] | None) -> list[ast.AST]:
    """The tree's nodes, less those whose lines hold none of `rows` (None: every node). A name
    is bound on its own line, so a subtree without one of those lines binds none of them. A
    function or class starts at its first decorator, above the line its `lineno` gives."""

    wanted = None if rows is None else sorted(rows)
    nodes: list[ast.AST] = []
    stack = [tree]
    while stack:
        node = stack.pop()
        first = getattr(node, "lineno", None)
        if wanted is not None and isinstance(first, int):
            last = getattr(node, "end_lineno", None) or first
            for decorator in getattr(node, "decorator_list", ()):
                first = min(first, decorator.lineno)
            index = bisect.bisect_left(wanted, first)
            if index == len(wanted) or wanted[index] > last:
                continue
        nodes.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return nodes


def python_bindings(tree: ast.AST, rows: Collection[int] | None = None) -> list[Binding]:
    """Every name the code binds to a literal (see literals): assignments (to names, attributes
    and `x["KEY"]`), annotated assignments with a value, keyword arguments, parameter defaults,
    the string keys of a dict and `os.environ.setdefault(KEY, ...)`; with `rows`, the ones on
    those rows. Lines count from 1 in the source the tree was parsed from."""

    found: list[Binding] = []
    for node in _nodes(tree, rows):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    found.extend(_bound(key.value, value, key.lineno))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                found.extend(_pairs(target, node.value))
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            found.extend(_pairs(node.target, node.value))
        elif isinstance(node, ast.keyword) and node.arg:
            found.extend(_bound(node.arg, node.value, node.lineno))
        elif isinstance(node, ast.Call) and _call_name(node) in _SETTERS and len(node.args) > 1:
            key = node.args[0]
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                found.extend(_bound(key.value, node.args[1], key.lineno))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            with_defaults = positional[len(positional) - len(args.defaults) :]
            for arg, default in zip(with_defaults, args.defaults, strict=True):
                found.extend(_bound(arg.arg, default, arg.lineno))
            for arg, kw_default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
                if kw_default is not None:
                    found.extend(_bound(arg.arg, kw_default, arg.lineno))
    return found


# A text names a credential only where it holds a hint of one (every guess and every name
# credential_name reads does): a file without one is not parsed or walked for bindings. The
# hints are read with plain substring and literal-led searches, quick on a large repository.
_STRONG_HINTS = ("token", "secret", "passw", "pwd")
_STRONG_HINT = re.compile(r"(?i)token|secret|passw|pwd")
_KEY_HINT = re.compile(r"(?i)(?:api|private|access)[_.\-]*key")
_SHORT_HINT = re.compile(r"(?i)pass|pw")


def _short_hint(text: str, match: re.Match[str]) -> bool:
    """`pass` or `pw` as a word of a name (DB_PASS, pass_word, dbPass, `pw:`), not as part of a
    longer word (passing) or Python's `pass` statement."""

    start, end = match.start(), match.end()
    before = text[start - 1] if start else " "
    after = text[end] if end < len(text) else " "
    if after.isalnum():
        return False
    if before in "_.-" or (after in "_.-" and not before.isalnum()):
        return True
    if text[start] == "P" and (before.islower() or before.isdigit()):
        return True
    return not before.isalnum() and text[end : end + 4].lstrip("\"' \t")[:1] in (":", "=")


def hinted(text: str) -> bool:
    """Whether a text may name a credential (see _STRONG_HINTS, _KEY_HINT, _short_hint)."""

    low = text.lower()
    if any(word in low for word in _STRONG_HINTS) or _KEY_HINT.search(text):
        return True
    return any(_short_hint(text, match) for match in _SHORT_HINT.finditer(text))


def _hints(text: str) -> list[int]:
    """Where in a text the hints of a credential name are."""

    found = [match.start() for match in _STRONG_HINT.finditer(text)]
    found += [match.start() for match in _KEY_HINT.finditer(text)]
    found += [m.start() for m in _SHORT_HINT.finditer(text) if _short_hint(text, m)]
    return found


CODE, STRING, DOCSTRING, COMMENT = "code", "string", "docstring", "comment"
# Python 3.12 reads an f-string as tokens from FSTRING_START to FSTRING_END, with the code in its
# braces between them (3.14's t-strings the same way); earlier versions as one STRING token.
_OPENING = frozenset(
    int(getattr(tokenize, name)) for name in ("FSTRING_START", "TSTRING_START")
    if hasattr(tokenize, name)
)  # fmt: skip
_CLOSING = frozenset(
    int(getattr(tokenize, name)) for name in ("FSTRING_END", "TSTRING_END")
    if hasattr(tokenize, name)
)  # fmt: skip
_END = 1 << 30


def _docstrings(tree: ast.AST, lines: Sequence[str]) -> set[tuple[int, int]]:
    """(row, column) where each docstring starts, the column counted in characters."""

    starts: set[tuple[int, int]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            row, offset = first.value.lineno, first.value.col_offset  # offset counts bytes
            text = lines[row - 1] if 0 < row <= len(lines) else ""
            starts.add((row, len(text.encode("utf-8")[:offset].decode("utf-8", "replace"))))
    return starts


def _spans(source: str, docstrings: set[tuple[int, int]]) -> dict[int, list[tuple[int, int, str]]]:
    """Per row, the (start, end, kind) columns of the strings and comments; raises when the
    source does not tokenize."""

    spans: dict[int, list[tuple[int, int, str]]] = {}

    def add(start: tuple[int, int], end: tuple[int, int], kind: str) -> None:
        (first, first_col), (last, last_col) = start, end
        for row in range(first, last + 1):
            spans.setdefault(row, []).append(
                (first_col if row == first else 0, last_col if row == last else _END, kind)
            )

    opened: list[tuple[int, int]] = []  # where each open f-string starts (they nest)
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in _OPENING:
            opened.append(tok.start)
        elif tok.type in _CLOSING and opened:
            start = opened.pop()
            if not opened:
                add(start, tok.end, STRING)
        elif opened:
            continue  # inside an f-string: read with it
        elif tok.type == tokenize.COMMENT:
            add(tok.start, (tok.start[0], _END), COMMENT)
        elif tok.type == tokenize.STRING:
            add(tok.start, tok.end, DOCSTRING if tok.start in docstrings else STRING)
    return spans


# Line breaks str.splitlines() counts and Python does not: with one of these, the lines the scan
# numbers and the lines Python numbers differ, so the file's guesses are read line by line, as
# text, and the literals its Python binds are moved to the lines the scan numbers (_scan_lines).
_OTHER_LINE_BREAKS = re.compile("[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
_PYTHON_LINE_BREAK = re.compile("\r\n|\r|\n")
_BREAK_IN_A_PYTHON_LINE = re.compile("[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def _scan_lines(python_lines: Sequence[str]) -> list[int]:
    """For each line Python numbers, the line str.splitlines() numbers that holds its first
    text: a form feed splits Python's line `\\fSECRET_KEY = ...` in two for the scan."""

    numbers: list[int] = []
    scan_line = 1
    for line in python_lines:
        pieces = _BREAK_IN_A_PYTHON_LINE.split(line)
        numbers.append(scan_line + next((i for i, p in enumerate(pieces) if p.strip()), 0))
        scan_line += len(pieces)
    return numbers


class PythonBlock:
    """Python source in a file: a whole .py file, or a python block of a Markdown file.

    `first` is the file line (from 1) of the block's first row; `code` holds one string per row,
    with Markdown indentation and REPL prompts removed and REPL output blanked."""

    def __init__(self, first: int, code: list[str], tree: ast.Module | None = None) -> None:
        self.first = first
        self.code = code
        self.source = "\n".join(code) + "\n"
        self.tree = tree
        self.parsed = tree is not None
        if tree is None:
            try:
                self.tree = ast.parse(self.source)
                self.parsed = True
            except (SyntaxError, ValueError, RecursionError):
                self.parsed = False
        self._spans: dict[int, list[tuple[int, int, str]]] | None = None
        self._read_spans = False
        self._bindings: dict[int, list[Binding]] | None = None

    def bindings(self) -> dict[int, list[Binding]]:
        """The literals the block binds to a name that may be a credential's (on a row with a
        hint of one, see hinted), by row."""

        if self._bindings is None:
            self._bindings = {}
            starts = [0]  # where each row starts in the source
            for line in self.code:
                starts.append(starts[-1] + len(line) + 1)
            rows = {bisect.bisect_right(starts, hint) for hint in _hints(self.source)}
            if self.tree is not None and rows:
                for binding in python_bindings(self.tree, rows):
                    if binding.line in rows:
                        self._bindings.setdefault(binding.line, []).append(binding)
        return self._bindings

    def spans(self) -> dict[int, list[tuple[int, int, str]]] | None:
        """The block's strings and comments by row, or None when it does not tokenize."""

        if not self._read_spans:
            self._read_spans = True
            if self.tree is not None:
                try:
                    self._spans = _spans(self.source, _docstrings(self.tree, self.code))
                except (tokenize.TokenError, SyntaxError, ValueError):
                    self._spans = None
        return self._spans

    def kept(self, row: int, match: re.Match[str], value: str) -> list[str]:
        """The values a guess on `row` reads (see the module's docstring), none when it reads
        no value. In code, they are the literals bound to the guessed name."""

        if not self.parsed:
            # Python that does not parse: no binding can be read, so a quoted value, or one
            # with a digit or that looks random.
            keep = bool(match.group("quote")) or holds_a_digit(value) or looks_random(value)
            return [value] if keep else []
        spans = self.spans()
        if spans is None:
            return [value]  # no reading: the line counts as it always did
        kind = next(
            (kind for start, end, kind in spans.get(row, ()) if start <= match.start() < end),
            CODE,
        )
        if kind == CODE:
            # The literals the row binds to the guessed name (`password` in `self._password`).
            guessed = _normal(match.string[match.start() : match.start("quote")])
            return [b.value for b in self.bindings().get(row, ()) if guessed in _normal(b.name)]
        if kind == DOCSTRING:
            return [value] if looks_random(value) else []
        return [value] if holds_a_digit(value) or looks_random(value) else []


_FENCE = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*\{?\.?(?P<info>[\w+-]*)")
_PYTHON_INFO = frozenset({"python", "py", "python3", "py3", "pycon"})
_PROMPT = re.compile(r"^(?:>>>|\.\.\.)(?: |$)")


def _markdown_blocks(lines: Sequence[str]) -> list[tuple[int, list[str], set[int]]]:
    """(first line, code rows, the file lines read as code) for each python block."""

    blocks: list[tuple[int, list[str], set[int]]] = []
    index = 0
    while index < len(lines):
        opening = _FENCE.match(lines[index])
        if opening is None:
            index += 1
            continue
        fence, indent = opening.group("fence"), len(opening.group("indent"))
        end = index + 1
        while end < len(lines) and not (
            lines[end].strip().startswith(fence[0] * len(fence))
            and lines[end].strip().strip(fence[0]) == ""
        ):
            end += 1
        if opening.group("info").lower() in _PYTHON_INFO:
            body = [
                line[min(indent, len(line) - len(line.lstrip())) :]
                for line in lines[index + 1 : end]
            ]
            repl = any(_PROMPT.match(line) for line in body)
            code: list[str] = []
            read: set[int] = set()
            for offset, line in enumerate(body):
                prompt = _PROMPT.match(line)
                if repl and prompt is None:
                    code.append("")  # REPL output: read as text
                    continue
                code.append(line[prompt.end() :] if prompt else line)
                read.add(index + 2 + offset)
            blocks.append((index + 2, code, read))
        index = end + 1
    return blocks


def reads_as_python(rel_path: str) -> bool:
    return rel_path.endswith(".py")


class FileReading:
    """How the credential guess reads one file: which lines are Python, and what they bind."""

    def __init__(self, rel_path: str, text: str, tree: ast.Module | None = None) -> None:
        self.rel_path = rel_path
        self.lines = text.splitlines()
        self._block_of: dict[int, PythonBlock] = {}
        self.blocks: list[PythonBlock] = []
        self._scan_line: list[int] | None = None  # by Python's line, when the two differ
        self.hinted = hinted(text)
        if not self.hinted:
            return  # names no credential: nothing to read
        if _OTHER_LINE_BREAKS.search(text):
            if reads_as_python(rel_path):  # guesses read as text; bindings read, moved
                python_lines = _PYTHON_LINE_BREAK.split(text)
                self._scan_line = _scan_lines(python_lines)
                self.blocks.append(PythonBlock(1, python_lines, tree))
            return
        if reads_as_python(rel_path):
            block = PythonBlock(1, self.lines, tree)
            self._add(block, range(1, len(self.lines) + 1))
        elif rel_path.lower().endswith(".md"):
            for first, code, read in _markdown_blocks(self.lines):
                if hinted("\n".join(code)):  # else nothing to read
                    self._add(PythonBlock(first, code), sorted(read))

    def _add(self, block: PythonBlock, lines: Sequence[int]) -> None:
        self.blocks.append(block)
        for line in lines:
            self._block_of[line] = block

    def _file_line(self, block: PythonBlock, row: int) -> int:
        if self._scan_line is not None and row <= len(self._scan_line):
            return self._scan_line[row - 1]
        return block.first + row - 1

    def kept_values(self, line_no: int, pattern: re.Pattern[str]) -> list[str]:
        """The values of the guesses `pattern` makes on a line that the reading keeps: every one
        on a line of text; in Python, the literals the code binds to the name, and the values a
        comment or string holds (see PythonBlock.kept)."""

        block = self._block_of.get(line_no)
        if block is None:
            line = self.lines[line_no - 1]
            return [_value(line, match) for match in pattern.finditer(line)]
        row = line_no - block.first + 1
        code = block.code[row - 1]
        return [
            value
            for match in pattern.finditer(code)
            for value in block.kept(row, match, _value(code, match))
        ]

    def bindings(self) -> list[Binding]:
        """Every name bound to a literal in the file's Python, and every key-value pair of a
        configuration file, with file lines."""

        found = [
            Binding(self._file_line(block, row), b.name, b.value)
            for block in self.blocks
            for row, bound in sorted(block.bindings().items())
            for b in bound
        ]
        if self.hinted and _configuration(self.rel_path):
            json = self.rel_path.lower().endswith(".json")
            for line_no, line in enumerate(self.lines, start=1):
                found.extend(Binding(line_no, key, value) for key, value in _key_values(line, json))
        return found


# Where a value written after a name ends: a space, a quote, or the punctuation of code around it
# (a call written after the name, `b64encode(userpass).decode()`, holds the value `b64encode`).
_VALUE_ENDS = frozenset("'\"`()[]{}<>,;")


def _value(line: str, match: re.Match[str]) -> str:
    start = end = match.start("value")
    while end < len(line) and not line[end].isspace() and line[end] not in _VALUE_ENDS:
        end += 1
    return line[start:end]


def _normal(name: str) -> str:
    """A name as the guess compares it: lower case, without `_`, `-`, spaces, `:` or `=`."""

    return re.sub(r"[\s:=_\-]", "", name).lower()


# --- configuration ---------------------------------------------------------------------------

CONFIGURATION_SUFFIXES = frozenset({".env", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".json"})
_KEY_VALUE = re.compile(
    r"""^\s*(?:export\s+|-\s+)?(?P<q>["']?)(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,99})(?P=q)"""
    r"""\s*[:=]\s*(?P<rest>.*)$"""
)
_JSON_PAIR = re.compile(r'"(?P<key>[^"\\\n]{1,100})"\s*:\s*"(?P<value>[^"\\\n]{0,2000})"')


def _configuration(rel_path: str) -> bool:
    name = rel_path.rsplit("/", 1)[-1].lower()
    return env_file(name) or os.path.splitext(name)[1] in CONFIGURATION_SUFFIXES


def _key_values(line: str, json: bool) -> list[tuple[str, str]]:
    """The key-value pairs of a configuration line: `KEY=value`, `export KEY="value"`,
    `key: value` (YAML, list items too), `key = "value"` (TOML, INI) or `"key": "value"`."""

    if json:
        return [(m.group("key"), m.group("value")) for m in _JSON_PAIR.finditer(line)]
    match = _KEY_VALUE.match(line)
    if match is None:
        return []
    rest = match.group("rest").strip()
    if rest[:1] in {'"', "'"}:
        closing = rest.find(rest[0], 1)
        return [(match.group("key"), rest[1:closing])] if closing > 0 else []
    words = rest.split()
    return [(match.group("key"), words[0])] if words else []
