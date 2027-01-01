"""What a Rust project's CI asks of rustc and clippy: its RUSTFLAGS and its clippy lint flags.

`gate fast` and `doctor` run clippy and `cargo test` as the CI runs them, so a warning the CI
denies fails here too. The CI writes its deny many ways: `-D warnings`, `-Dwarnings`, `--deny
warnings` or `--deny=warnings` after clippy's `--`, or in a `RUSTFLAGS` (or
`CARGO_ENCODED_RUSTFLAGS`) set for the whole workflow, one job or one step (dtolnay/semver sets
`RUSTFLAGS: -Dwarnings` for its whole workflow). This module reads each `cargo clippy` and
`cargo test` a CI file runs, with the variables and the toolchain it runs under. It keeps the
flags that set a lint's level, as the CI wrote them, and leaves out those that change how or
which code is built (`-Z...`, a job's own `--cfg`, `-C`, `--target`), which only the CI's
toolchain or machine may take; a `--cfg` the whole workflow sets stays, since every job builds
the code with it. An argument the CI computes when it runs (`${{ matrix.features }}`, `$CRATE`)
is not known here and is left out.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

# The variables cargo reads rustc's flags from. The encoded one wins when both are set, and
# separates its flags with the unit separator, so one flag may hold a space.
ENCODED_RUSTFLAGS = "CARGO_ENCODED_RUSTFLAGS"
RUSTFLAGS_VARIABLES = (ENCODED_RUSTFLAGS, "RUSTFLAGS")
# rustc's options that set a lint's level, and the level each sets.
_LINT_OPTIONS = {
    "-D": "deny",
    "--deny": "deny",
    "-W": "warn",
    "--warn": "warn",
    "-A": "allow",
    "--allow": "allow",
    "-F": "forbid",
    "--forbid": "forbid",
    "--force-warn": "force-warn",
    "--cap-lints": "cap-lints",
}
_SHORT_LINT_OPTIONS = ("-D", "-W", "-A", "-F")
# The levels at which a lint fails code (`warn` does under `-D warnings`).
_FAILING_LEVELS = frozenset({"deny", "warn", "forbid", "force-warn"})
# rustc's options that take a value and are left out with it: they change how the code is built
# (`-C`, `-Z`) or which code is built (`--cfg`), not what counts as an error, and some only the
# CI's toolchain or machine takes (`-Z` is nightly's alone). A `--cfg` the whole workflow sets
# stays (`CargoRun.cfgs`): it is how every job builds the code.
_SHORT_LEFT_OUT = ("-C", "-Z", "-L", "-l", "-o")
_LEFT_OUT_OPTIONS = frozenset(
    {
        *_SHORT_LEFT_OUT,
        "--codegen",
        "--cfg",
        "--check-cfg",
        "--edition",
        "--target",
        "--crate-type",
        "--crate-name",
        "--extern",
        "--emit",
        "--print",
        "--out-dir",
        "--explain",
        "--sysroot",
        "--remap-path-prefix",
        "--error-format",
        "--json",
        "--color",
        "--diagnostic-width",
        "--env-set",
    }
)


@dataclass(frozen=True)
class LintFlag:
    """One option that sets a lint's level, as the CI wrote it: `-Dwarnings`, `-D clippy::all`."""

    words: tuple[str, ...]
    level: str
    lint: str

    @property
    def toolchain_bound(self) -> bool:
        """Whether it fails code on a lint that the toolchain decides on: a lint or lint group
        that one rustc or clippy version reports and another does not. `-D warnings` is not one:
        it makes whatever warns an error, here as in the CI. Allowing a lint never fails code."""

        return self.level in _FAILING_LEVELS and self.lint.replace("-", "_") != "warnings"


def _arguments(words: Sequence[str]) -> Iterator[tuple[tuple[str, ...], str, str]]:
    """rustc's arguments one at a time: the words as written, the option ("" for a word that is
    none of the options above) and its value (`-Dwarnings` and `-D warnings` give `-D`,
    `warnings`)."""

    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word.startswith("--"):
            option, equals, value = word.partition("=")
            inline = bool(equals)
        elif word[:2] in (*_SHORT_LINT_OPTIONS, *_SHORT_LEFT_OUT) and len(word) > 2:
            option, value, inline = word[:2], word[2:], True
        else:
            option, value, inline = word, "", False
        if option not in _LINT_OPTIONS and option not in _LEFT_OUT_OPTIONS:
            yield (word,), "", ""
        elif inline or index >= len(words):
            yield (word,), option, value
        else:
            yield (word, words[index]), option, words[index]
            index += 1


def _lint_flag(written: tuple[str, ...], option: str, value: str) -> LintFlag | None:
    # A lint the CI names only when it runs (`${{ matrix.lint }}`, `$LINT`) is not known here.
    if option not in _LINT_OPTIONS or not value or "$" in value:
        return None
    return LintFlag(written, _LINT_OPTIONS[option], value)


def lint_flags(words: Sequence[str]) -> tuple[LintFlag, ...]:
    """The options among rustc's arguments that set a lint's level, as they are written
    (`-D warnings`, `-Dwarnings`, `--deny warnings`, `--deny=warnings`, `-W clippy::pedantic`).
    Every other argument is left out, with its value (`--cfg x`, `-Zrandomize-layout`)."""

    found = (_lint_flag(*argument) for argument in _arguments(words))
    return tuple(flag for flag in found if flag is not None)


def without_toolchain_lints(words: Sequence[str]) -> list[str]:
    """rustc's arguments without the lint flags a toolchain decides on (`-D clippy::pedantic`,
    see `LintFlag.toolchain_bound`); every other word stays as written."""

    kept: list[str] = []
    for argument in _arguments(words):
        flag = _lint_flag(*argument)
        if flag is None or not flag.toolchain_bound:
            kept.extend(argument[0])
    return kept


def flag_words(flags: Iterable[LintFlag]) -> list[str]:
    return [word for flag in flags for word in flag.words]


def variable_words(name: str, value: str) -> list[str]:
    """The flags a RUSTFLAGS variable holds (the encoded one separates them with \\x1f)."""

    return value.split("\x1f") if name == ENCODED_RUSTFLAGS else value.split()


def variable_value(name: str, words: Sequence[str]) -> str:
    return ("\x1f" if name == ENCODED_RUSTFLAGS else " ").join(words)


def variable_flags(name: str, value: str) -> tuple[LintFlag, ...]:
    return lint_flags(variable_words(name, value))


def _cfgs(words: Sequence[str]) -> list[tuple[tuple[str, ...], str]]:
    """Each `--cfg` among rustc's arguments, as written, with the cfg it sets."""

    return [(written, value) for written, option, value in _arguments(words) if option == "--cfg"]


_VERSION = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
_CHANNELS = ("stable", "beta", "nightly")


def toolchain_matches(toolchain: str, channel: str, version: str) -> bool:
    """Whether a toolchain the CI names (`stable`, `nightly-2026-11-30`, `1.70`) is the one here,
    whose channel and version rustc reports: the same channel, or for a pinned version, the
    same release."""

    name = toolchain.strip().lower()
    if _VERSION.match(name):
        return channel == "stable" and (version == name or version.startswith(f"{name}."))
    return name.split("-", 1)[0] in _CHANNELS and name.split("-", 1)[0] == channel


@dataclass(frozen=True)
class CargoRun:
    """One `cargo clippy` or `cargo test` that a CI file runs, with what it runs under."""

    subcommand: str  # clippy or test
    args: tuple[str, ...]  # cargo's own arguments, less those of the CI's machine
    lints: tuple[LintFlag, ...]  # clippy's lint flags, after its `--`
    variable: str  # the variable `rustflags` came from, "" when the CI sets neither
    rustflags: tuple[LintFlag, ...]
    toolchains: tuple[str, ...]  # what it runs on; none named: the CI's default toolchain
    folder: str  # where it runs, from the repository root; "" when not known here
    source: str  # the CI file
    cfgs: tuple[str, ...] = ()  # the `--cfg` words of the variable that the whole workflow sets
    test_selection: str = ""  # a CI option that can change the default set of tests
    workspace: Literal["none", "all", "unresolved"] = "none"
    order_supported: bool = False

    def strictness(self) -> tuple[bool, int]:
        """What makes one run of the CI stricter than another: whether it denies warnings, then
        how many lints it can fail on."""

        flags = (*self.rustflags, *self.lints)
        denies = any(
            flag.level in {"deny", "forbid"} and not flag.toolchain_bound for flag in flags
        )
        return denies, sum(flag.level in _FAILING_LEVELS for flag in flags)

    def env(self) -> tuple[tuple[str, str], ...]:
        """The variable to run with: the CI's lint flags, beside the `--cfg` the whole workflow
        builds with (the variable replaces the project's own `build.rustflags`); none when the
        CI sets no lint flag."""

        if not self.rustflags:
            return ()
        words = [*self.cfgs, *flag_words(self.rustflags)]
        return ((self.variable, variable_value(self.variable, words)),)


def merged_toolchains(each: Iterable[tuple[str, ...]]) -> tuple[str, ...]:
    """The toolchains several runs of the CI run on, in order; none when one of them names
    none (it runs on the CI's default toolchain, which is not known here)."""

    merged: dict[str, None] = {}
    for toolchains in each:
        if not toolchains:
            return ()
        merged.update(dict.fromkeys(toolchains))
    return tuple(merged)


def _rustflags(env: Mapping[str, str]) -> tuple[str, tuple[LintFlag, ...]]:
    for name in RUSTFLAGS_VARIABLES:
        if name in env:
            return name, variable_flags(name, env[name])
    return "", ()


_EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_ENV_EXPRESSION = re.compile(r"^env\.(?P<name>[A-Za-z_][A-Za-z0-9_]*)$")
_MATRIX_EXPRESSION = re.compile(r"^matrix\.(?P<key>[A-Za-z_][\w-]*)$")
# A step's `if:` that picks matrix entries by one value: `matrix.rust == 'nightly'`.
_MATRIX_CONDITION = re.compile(
    r"""^\s*(?:\$\{\{\s*)?matrix\.(?P<key>[A-Za-z_][\w-]*)\s*(?P<op>==|!=)\s*"""
    r"""(?P<quote>['"])(?P<value>[^'"]*)(?P=quote)\s*(?:\}\})?\s*$"""
)
_SHELL_VARIABLE = re.compile(r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<bare>[A-Za-z_]\w*))")
_ASSIGNMENT = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>.*)$", re.S)
_CONTINUATION = re.compile(r"\\\r?\n")
_PUNCTUATION = frozenset("();<>|&")
_CARGO = ("cargo", "cargo.exe")
# Words in front of a command that run it as it is: `env`, and the shell's `then cargo test`.
_COMMAND_PREFIXES = frozenset({"env", "then", "do", "else", "time", "exec", "!", "{"})
# Options of `cargo clippy` that change files: such a run fixes the code, it checks nothing.
_FIXES = frozenset({"--fix", "--allow-dirty", "--allow-staged", "--allow-no-vcs", "--broken-code"})
# A `cargo clippy` or `cargo test` on one line of a CI file that is not a GitHub workflow, with
# the variables set in front of it.
_CARGO_LINE = re.compile(
    r"(?:^|[\s\"'`(;&|])(?P<command>(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+|env\s+)*"
    r"cargo\s+(?:\+\S+\s+)?(?:clippy|test|nextest\s+run)\b.*)$"
)


def _resolved(text: str, env: Mapping[str, str]) -> str:
    """`text` with `${{ env.NAME }}` replaced by its value. Any other expression, and a variable
    the env here does not hold, is one the CI computes when it runs: it stays an expression
    (`${{?}}`, one word), which is never read as a flag or an argument."""

    def value(match: re.Match[str]) -> str:
        name = _ENV_EXPRESSION.match(match.group(1))
        return env.get(name.group("name"), "${{?}}") if name else "${{?}}"

    return _EXPRESSION.sub(value, text)


def _env_block(node: Any, context: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(node, dict):
        return {}
    return {
        str(name): _resolved(value, context)
        for name, value in node.items()
        if isinstance(value, str)
    }


def _matrix(job: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """Each matrix variable of a job, with its values (those of `include` entries too)."""

    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return {}
    values: dict[str, list[str]] = {}
    for key, items in matrix.items():
        if key not in ("include", "exclude") and isinstance(items, list):
            values[str(key)] = [item for item in items if isinstance(item, str)]
    included = matrix.get("include")
    for entry in included if isinstance(included, list) else []:
        for key, item in entry.items() if isinstance(entry, dict) else ():
            if isinstance(item, str):
                values.setdefault(str(key), []).append(item)
    return {key: tuple(dict.fromkeys(items)) for key, items in values.items()}


def _toolchains_named(
    text: str, matrix: Mapping[str, tuple[str, ...]], env: Mapping[str, str]
) -> tuple[tuple[str, ...], str]:
    """The toolchains a `toolchain:` input names (a value of the env, `${{ env.rust_stable }}`,
    stands for itself), and the matrix variable they come from."""

    text = text.strip()
    expression = _EXPRESSION.fullmatch(text)
    if expression is None:
        return (text,), ""
    named = _ENV_EXPRESSION.match(expression.group(1))
    if named and env.get(named.group("name"), "").strip():
        return (env[named.group("name")].strip(),), ""
    key = _MATRIX_EXPRESSION.match(expression.group(1))
    if key and matrix.get(key.group("key")):
        return matrix[key.group("key")], key.group("key")
    return (text,), ""  # computed when the CI runs: it matches no toolchain here


def _setup_toolchains(
    action: str, inputs: Any, matrix: Mapping[str, tuple[str, ...]], env: Mapping[str, str]
) -> tuple[tuple[str, ...], str] | None:
    """The toolchains a setup step installs (dtolnay/rust-toolchain, actions-rs/toolchain,
    actions-rust-lang/setup-rust-toolchain), or None for any other step."""

    name, _, ref = action.partition("@")
    if "toolchain" not in name.lower():
        return None
    wanted = inputs.get("toolchain") if isinstance(inputs, dict) else None
    if isinstance(wanted, str) and wanted.strip():
        return _toolchains_named(wanted, matrix, env)
    # dtolnay/rust-toolchain names it in the ref; @clippy and @miri install a nightly.
    ref = {"clippy": "nightly", "miri": "nightly"}.get(ref, ref)
    if name.lower() == "dtolnay/rust-toolchain" and (ref in _CHANNELS or _VERSION.match(ref)):
        return (ref,), ""
    return None


def _on_condition(toolchains: tuple[str, ...], key: str, condition: Any) -> tuple[str, ...]:
    """The matrix toolchains a step runs on, when its `if:` picks some by their value."""

    found = _MATRIX_CONDITION.match(condition) if isinstance(condition, str) else None
    if not key or found is None or found.group("key") != key:
        return toolchains
    same = found.group("op") == "=="
    return tuple(name for name in toolchains if (name == found.group("value")) is same)


def _folder(path: str) -> str:
    """A working directory relative to the repository root ("." for the root), or "" when it
    is outside the repository or computed when the CI runs."""

    if not path or "$" in path:
        return ""
    folder = posixpath.normpath(path.replace("\\", "/"))
    if folder.startswith("/") or folder == ".." or folder.startswith("../"):
        return ""
    return folder


def _commands(script: str) -> list[list[str]]:
    """The simple commands of a shell script, as words, without their redirections. A line the
    shell's quoting rules cannot split is left out."""

    commands: list[list[str]] = []
    for line in _CONTINUATION.sub(" ", script).splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:
            continue
        current: list[str] = []
        redirected = False
        for word in words:
            if redirected:
                redirected = False
                continue
            if word and set(word) <= _PUNCTUATION:
                if "<" in word or ">" in word:
                    if current and current[-1].isdigit():
                        current.pop()  # the descriptor of `2>&1`
                    redirected = True
                    continue
                if current:
                    commands.append(current)
                current = []
                continue
            current.append(word)
        if current:
            commands.append(current)
    return commands


def _assignments(words: list[str], env: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """The variables a command sets in front of itself (`RUSTFLAGS=-Dwarnings cargo test`,
    `env RUSTFLAGS=... cargo test`), and the command."""

    assigned: dict[str, str] = {}
    index = 0
    while index < len(words):
        found = _ASSIGNMENT.match(words[index])
        if found is None and words[index] not in _COMMAND_PREFIXES:
            break
        if found is not None:
            assigned[found.group("name")] = _expanded(found.group("value"), {**env, **assigned})
        index += 1
    return assigned, words[index:]


def _expanded(text: str, known: Mapping[str, str]) -> str:
    """`text` with `$NAME` and `${NAME}` replaced by their values (unset: empty, as a shell
    does)."""

    return _SHELL_VARIABLE.sub(
        lambda match: known.get(match.group("braced") or match.group("bare"), ""), text
    )


# cargo's options about the lock file and the network: the CI's machine may write the lock
# file first (a library commits none), and whether it changed is another check's question.
_LOCK_OPTIONS = frozenset({"--locked", "--frozen", "--offline"})
# cargo's options left out with their value: `-Z` (nightly's alone), a `--target` (its standard
# library may not be installed here), the output format (sdetkit reads cargo's own words) and
# the manifest's path (the check runs in the manifest's folder).
_LEFT_OUT_WITH_VALUE = ("-Z", "--target", "--message-format", "--manifest-path")
# cargo's options that take a value: one the CI computes when it runs is left out with them.
_VALUE_OPTIONS = frozenset(
    {
        *_LEFT_OUT_WITH_VALUE,
        "-p",
        "--package",
        "--exclude",
        "-F",
        "--features",
        "-j",
        "--jobs",
        "--profile",
        "--target-dir",
        "--manifest-path",
        "--color",
        "--config",
        "--bin",
        "--example",
        "--test",
        "--bench",
    }
)


def _cargo_args(words: Sequence[str]) -> list[str]:
    """cargo's arguments without those of the CI's machine or toolchain (`-Z` options, a
    `--target`, the lock file options), its output format, and any the CI computes when it runs
    (a `${{ matrix.features }}`, a `$CRATE`), left out with the option they are the value of."""

    args: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word in _LEFT_OUT_WITH_VALUE:
            index += 1
        elif "$" in word:
            if args and args[-1] in _VALUE_OPTIONS:
                args.pop()
        elif word.partition("=")[0] not in _LEFT_OUT_WITH_VALUE and not word.startswith("-Z"):
            if word not in _LOCK_OPTIONS:
                args.append(word)
    return args


def _manifest_folder(args: Sequence[str], folder: str) -> str:
    """Where `cargo test --manifest-path <dir>/Cargo.toml` runs the tests (and clippy lints);
    "" when the CI computes the path when it runs."""

    for index, word in enumerate(args):
        option, equals, value = word.partition("=")
        if option != "--manifest-path":
            continue
        path = value if equals else (args[index + 1] if index + 1 < len(args) else "")
        if not folder or "$" in path:
            return ""
        return _folder(posixpath.join(folder, posixpath.dirname(path)))
    return folder


def _test_selection(own: Sequence[str], after: Sequence[str]) -> str:
    """Name a CI selection that a shuffle of plain cargo test cannot verify."""

    for word in own:
        option = word.partition("=")[0]
        if option.startswith(("-F", "-p")):
            return option[:2]
        if option in {
            "--all-features",
            "--features",
            "--no-default-features",
            "--package",
            "--workspace",
            "--all",
            "--exclude",
            "--target",
            "--all-targets",
            "--lib",
            "--doc",
            "--bin",
            "--bins",
            "--example",
            "--examples",
            "--test",
            "--tests",
            "--bench",
            "--benches",
            "--run-ignored",
        }:
            return option
    return next((arg for arg in after if arg in {"--include-ignored", "--ignored"}), "")


def _cargo_run(
    words: Sequence[str],
    env: Mapping[str, str],
    toolchains: tuple[str, ...],
    folder: str,
    source: str,
    workflow_cfgs: frozenset[str] = frozenset(),
) -> CargoRun | None:
    """A `cargo clippy` or `cargo test` command (`cargo +nightly clippy`, `cargo nextest run`),
    read with the variables it runs under (keeping the `--cfg` of `workflow_cfgs` they set);
    None for any other command."""

    if list(words[:2]) == ["rustup", "run"] and len(words) > 2:  # rustup run nightly cargo ...
        toolchains, words = (words[2],), words[3:]
    # A command run through another (`nix develop --command cargo clippy`, `timeout 600 env
    # RUSTFLAGS=-Dwarnings cargo test`) is still the CI's command, with what `env` sets for it.
    named = [index for index, word in enumerate(words) if PurePosixPath(word).name in _CARGO]
    if not named:
        return None
    wrapper, words = list(words[: named[0]]), words[named[0] :]
    if "env" in wrapper:
        env = {**env, **_assignments(wrapper[wrapper.index("env") :], env)[0]}
    rest = list(words[1:])
    if rest and rest[0].startswith("+"):
        toolchains, rest = (rest[0][1:],), rest[1:]
    cargo_test = rest[:1] == ["test"]
    if rest[:1] in (["clippy"], ["test"]):
        subcommand, rest = rest[0], rest[1:]
    elif rest[:2] == ["nextest", "run"]:
        subcommand, rest = "test", rest[2:]
    else:
        return None
    cut = rest.index("--") if "--" in rest else len(rest)
    own, after = rest[:cut], rest[cut + 1 :]
    # Check the original words. Normalization drops dynamic options and target
    # flags, which must never turn a restricted selection into the full workspace.
    workspace: Literal["none", "all", "unresolved"] = "none"
    if subcommand == "test" and any(word in {"--workspace", "--all"} for word in own):
        workspace = "all" if cargo_test and len(rest) == 1 else "unresolved"
    if subcommand == "clippy" and any(word.partition("=")[0] in _FIXES for word in own):
        return None
    variable, rustflags = _rustflags(env)
    value = variable_words(variable, env[variable]) if variable else []
    cfgs = tuple(word for written, cfg in _cfgs(value) if cfg in workflow_cfgs for word in written)
    return CargoRun(
        subcommand=subcommand,
        args=tuple(_cargo_args(own)),
        lints=lint_flags(after) if subcommand == "clippy" else (),
        variable=variable,
        rustflags=rustflags,
        toolchains=toolchains,
        folder=_manifest_folder(own, folder),
        source=source,
        cfgs=cfgs,
        test_selection=_test_selection(own, after) if subcommand == "test" else "",
        workspace=workspace,
        order_supported=cargo_test and (set(rest) <= _LOCK_OPTIONS or workspace == "all"),
    )


def _workflow_runs(source: str, workflow: Mapping[str, Any]) -> list[CargoRun]:
    """Each `cargo clippy` and `cargo test` a GitHub workflow runs, with the env of the
    workflow, the job and the step, and the toolchains the job set up."""

    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict):
        return []
    workflow_env = _env_block(workflow.get("env"), {})
    workflow_folder = _run_default(workflow)
    # A `--cfg` in the RUSTFLAGS of the whole workflow is how every job builds the code; one a
    # job or a step adds builds what that job alone tests (semver's node tests).
    variable = _rustflags(workflow_env)[0]
    flags = variable_words(variable, workflow_env[variable]) if variable else []
    workflow_cfgs = frozenset(cfg for _, cfg in _cfgs(flags))
    runs: list[CargoRun] = []
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        if _may_fail(job):
            continue  # what fails in it does not fail the CI
        job_env = {**workflow_env, **_env_block(job.get("env"), workflow_env)}
        job_folder = _run_default(job) or workflow_folder
        matrix = _matrix(job)
        toolchains: tuple[str, ...] = ()
        key = ""
        steps = job.get("steps")
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            env = {**job_env, **_env_block(step.get("env"), job_env)}
            action = step.get("uses")
            if isinstance(action, str):
                installed = _setup_toolchains(action, step.get("with"), matrix, env)
                if installed is not None:
                    toolchains, key = installed
                continue
            script = step.get("run")
            if not isinstance(script, str) or _may_fail(step):
                continue
            folder = _folder(str(step.get("working-directory") or job_folder or "."))
            here = _on_condition(toolchains, key, step.get("if"))
            if toolchains and not here:
                continue  # its `if:` leaves out every toolchain of the matrix: it never runs
            for words in _commands(_resolved(script, env)):
                assigned, command = _assignments(words, env)
                if command[:1] == ["export"]:
                    env.update(_assignments(command[1:], env)[0])
                    continue
                if command[:1] == ["cd"]:
                    folder = _cd(folder, command[1:])
                    continue
                if command[:2] == ["rustup", "default"] or command[:3] == [
                    "rustup",
                    "override",
                    "set",
                ]:
                    toolchains = here = (command[-1],)
                    key = ""
                    continue
                run = _cargo_run(command, {**env, **assigned}, here, folder, source, workflow_cfgs)
                if run is not None:
                    runs.append(run)
    return runs


def _cd(folder: str, args: Sequence[str]) -> str:
    """Where the commands after the CI's `cd` run; "" (not known here) for the home folder, a
    computed or absolute path, or one outside the repository."""

    target = args[0] if args else ""
    if not folder or not target or target.startswith(("-", "~")):
        return ""
    return _folder(posixpath.join(folder, target))


def _may_fail(node: Mapping[str, Any]) -> bool:
    """A job or step with `continue-on-error: true`: its failure does not fail the CI."""

    return str(node.get("continue-on-error", "")).strip().lower() == "true"


def _run_default(node: Mapping[str, Any]) -> str:
    """The `defaults: run: working-directory:` of a workflow or a job."""

    defaults = node.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    folder = run.get("working-directory") if isinstance(run, dict) else None
    return folder if isinstance(folder, str) else ""


def _text_runs(source: str, text: str) -> list[CargoRun]:
    """Each `cargo clippy` and `cargo test` on a line of a CI file read as text (GitLab CI, a
    Jenkinsfile, a workflow this reader cannot read), with the variables set in front of it."""

    runs: list[CargoRun] = []
    for line in _CONTINUATION.sub(" ", text).splitlines():
        found = _CARGO_LINE.search(line)
        if found is None:
            continue
        for words in _commands(found.group("command").rstrip().rstrip("\"'`")):
            assigned, command = _assignments(words, {})
            run = _cargo_run(command, assigned, (), ".", source)
            if run is not None:
                runs.append(run)
    return runs


def ci_runs(root: Path, ci_files: tuple[str, ...]) -> tuple[CargoRun, ...]:
    """Each `cargo clippy` and `cargo test` the CI files run."""

    runs: list[CargoRun] = []
    for rel in ci_files:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "cargo" not in text:
            continue
        workflow: Any = None
        if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
            # verify change's reader of CI files; loaded only for a Rust project's workflows.
            from .ci_weakening import read_yaml

            workflow = read_yaml(text)
        if isinstance(workflow, dict):
            runs.extend(_workflow_runs(rel, workflow))
        else:
            runs.extend(_text_runs(rel, text))
    return tuple(runs)
