"""One repository model shared by gate, doctor, init and fit.

The adoption surface already discovers what a repository is made of across
Python, JavaScript/TypeScript, Go, Java, Rust, .NET and C++, and which CI
systems run it. This module reads that discovery once and answers the
questions the decision commands ask, so they stop re-detecting the repository
with their own Python-only checks.

Discovery is read-only. The model names the repository's own test commands;
it never decides on its own to run them.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shlex
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from ._toml import loads as _toml_loads
from .adoption_surface import discover_adoption_surface
from .adoption_surface.core import shared_walk, walk_files
from .security import safe_path

if TYPE_CHECKING:
    from .rust_ci import CargoRun

SCHEMA_VERSION = "sdetkit.repo_model.v1"

CI_SURFACES = frozenset({"azure_devops", "circleci", "github_actions", "gitlab_ci", "jenkins"})
# A workspace's proof runs in this order; a later stage needs the earlier ones.
SUITE_STAGES = ("configure", "build", "test")
_TRUSTED_CONFIDENCE = frozenset({"high", "medium"})
# Lint and format tools whose presence in a CI file means CI enforces code quality.
CI_QUALITY_TOOLS = (
    "cargo clippy",
    "cargo fmt",
    "checkstyle",
    "clang-format",
    "clang-tidy",
    "dotnet format",
    "eslint",
    "flake8",
    "gofmt",
    "golangci-lint",
    "mypy",
    "pre-commit",
    "prettier",
    "pylint",
    "ruff",
    "spotless",
)
# Security scanners whose presence in a CI file means CI scans the code or dependencies.
CI_SECURITY_TOOLS = (
    "bandit",
    "cargo audit",
    "codeql",
    "dependency-check",
    "gitleaks",
    "gosec",
    "govulncheck",
    "grype",
    "npm audit",
    "osv-scanner",
    "pip-audit",
    "pnpm audit",
    "semgrep",
    "snyk",
    "trivy",
    "trufflehog",
    "yarn audit",
)
# The reason a check written for sdetkit's own repository gives on any other project.
SDETKIT_INTERNAL = "sdetkit-internal check, not applicable"


def is_sdetkit_source(root: Path) -> bool:
    """True for sdetkit's own repository: its pyproject.toml names the project `sdetkit`."""

    try:
        data = _toml_loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    project = data.get("project")
    return isinstance(project, dict) and project.get("name") == "sdetkit"


_PYTHON_TEST_DIRS = ("tests", "test")
# The scripts in package.json a project checks its own code with, by what they check, in the
# order the names are tried. A script named `format` or `lint:fix` changes files: not a check.
CHECK_SCRIPT_NAMES: Mapping[str, tuple[str, ...]] = {
    "lint": ("lint", "lint:check", "check:lint", "eslint"),
    "format": (
        "format:check",
        "check:format",
        "fmt:check",
        "check:fmt",
        "prettier:check",
        "check:prettier",
        "format-check",
        "check-format",
    ),
    "types": (
        "typecheck",
        "type-check",
        "types",
        "check:types",
        "check:type",
        "types:check",
        "type:check",
        "check-types",
        "tsc",
    ),
}
# A flag that makes a script change files (`--fix`, `--write`) or never end (`--watch`).
_NOT_A_CHECK = re.compile(r"(?<![\w-])(?:--fix|--write|--watch|-w)(?![\w-])")
# `npm run lint:js`, `pnpm lint:js`, `yarn lint:js`: another script of the same package.json.
_SCRIPT_CALL = re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run(?:-script)?\s+)?(?P<name>[^\s&|;]+)")
# `run-s lint:*`, `npm-run-all -p lint:*`: scripts by name or by glob.
_SCRIPT_RUNNER = re.compile(r"\b(?:run-s|run-p|npm-run-all2?)\s+(?P<names>[^&|;]+)")
_LOCKFILES = (
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("bun.lock", "bun"),
    ("bun.lockb", "bun"),
    ("package-lock.json", "npm"),
)


@dataclass(frozen=True)
class TestSuite:
    """One workspace's own test command chain (configure, build, test).

    A Rust suite runs with the RUSTFLAGS of the CI's own test job (`env`, read from `env_from`),
    which runs on `toolchains` (none named: the CI's default toolchain).
    """

    ecosystem: str
    working_directory: str
    commands: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    env_from: str = ""
    toolchains: tuple[str, ...] = ()
    rust_test_selection: str = ""
    unresolved_rust_workspace: str = ""

    @property
    def step_id(self) -> str:
        if self.working_directory == ".":
            return f"tests:{self.ecosystem}"
        return f"tests:{self.ecosystem}:{self.working_directory}"

    @property
    def environment(self) -> dict[str, str]:
        """The variables the suite runs with, besides the caller's own."""

        return dict(self.env)

    def argv(self) -> list[list[str]]:
        return [shlex.split(command) for command in self.commands]

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "ecosystem": self.ecosystem,
            "working_directory": self.working_directory,
            "commands": list(self.commands),
            "evidence": list(self.evidence),
            **(
                {"unresolved_rust_workspace": self.unresolved_rust_workspace}
                if self.unresolved_rust_workspace
                else {}
            ),
            **_ci_dict(self.env, self.env_from, self.toolchains),
        }


@dataclass(frozen=True)
class CheckScript:
    """A check a workspace defines for its own code, such as the `lint` script of package.json.

    Clippy runs as the CI runs it, one check for each distinct clippy run of the CI: its targets
    and lint flags in `command`, the RUSTFLAGS of that run in `env` (read from `env_from`), and
    the toolchains the CI runs it on in `toolchains` (none named: the CI's default toolchain).
    The second and later checks of one folder are told apart by `variant` (`lint:rust#2`).
    """

    kind: str  # lint, format or types
    ecosystem: str
    working_directory: str
    script: str
    command: str
    evidence: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    env_from: str = ""
    toolchains: tuple[str, ...] = ()
    variant: int = 1

    @property
    def step_id(self) -> str:
        if self.working_directory == ".":
            base = f"{self.kind}:{self.ecosystem}"
        else:
            base = f"{self.kind}:{self.ecosystem}:{self.working_directory}"
        return base if self.variant <= 1 else f"{base}#{self.variant}"

    @property
    def environment(self) -> dict[str, str]:
        """The variables the check runs with, besides the caller's own."""

        return dict(self.env)

    def argv(self) -> list[str]:
        return shlex.split(self.command)

    def without_toolchain_lints(self) -> CheckScript:
        """This check without the lints and lint groups that a toolchain decides on: what fails
        it on any toolchain (`-D warnings`), with the lints the CI allows. Lints differ between
        clippy versions, so a lint that the CI denies on another toolchain than this one, and
        only this one reports, does not prove the CI would fail."""

        from .rust_ci import (
            RUSTFLAGS_VARIABLES,
            variable_value,
            variable_words,
            without_toolchain_lints,
        )

        words = self.argv()
        if "--" in words:
            cut = words.index("--")
            kept = without_toolchain_lints(words[cut + 1 :])
            words = [*words[:cut], *(["--", *kept] if kept else [])]
        env: list[tuple[str, str]] = []
        for name, value in self.env:
            if name not in RUSTFLAGS_VARIABLES:
                env.append((name, value))
                continue
            flags = without_toolchain_lints(variable_words(name, value))
            if flags:
                env.append((name, variable_value(name, flags)))
        return replace(self, command=shlex.join(words), env=tuple(env))

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "kind": self.kind,
            "ecosystem": self.ecosystem,
            "working_directory": self.working_directory,
            "script": self.script,
            "command": self.command,
            "evidence": list(self.evidence),
            **_ci_dict(self.env, self.env_from, self.toolchains),
        }


def _ci_dict(
    env: tuple[tuple[str, str], ...], env_from: str, toolchains: tuple[str, ...]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if env:
        out["env"], out["env_from"] = dict(env), env_from
    if toolchains:
        out["toolchains"] = list(toolchains)
    return out


# Maven reads build/defaultGoal when the invocation supplies no goals. The flags
# that just print help or the version are deliberately absent.
_MAVEN_FLAGS = frozenset(
    """-B --batch-mode -e --errors -V --show-version -ntp --no-transfer-progress
    -q --quiet -X --debug -o --offline -U --update-snapshots -nsu --no-snapshot-updates
    -N --non-recursive -C --strict-checksums -c --lax-checksums -ff --fail-fast
    -fae --fail-at-end --no-plugin-updates""".split()
)
_MAVEN_OPTIONS = frozenset(
    """-D --define -f --file -P --activate-profiles -s --settings -gs --global-settings
    --color -T --threads -l --log-file -t --toolchains -gt --global-toolchains -b --builder""".split()
)
_MAVEN_SKIP = {
    "checkstyle.skip": "checkstyle",
    "spotless.check.skip": "spotless",
    "spotless.skip": "spotless",
}
_MAVEN_LINTERS = {
    "checkstyle": "org.apache.maven.plugins:maven-checkstyle-plugin",
    "spotless": "com.diffplug.spotless:spotless-maven-plugin",
}


@dataclass
class _MavenRun:
    pom: str = ""
    goals: list[str] = field(default_factory=list)
    profiles: set[str] = field(default_factory=set)
    properties: dict[str, str] = field(default_factory=dict)


def _maven_args(args: Sequence[str]) -> _MavenRun:
    """Separate goals from option values. Unknown options cannot establish a default run."""
    run = _MavenRun()
    remaining = iter(args)
    for arg in remaining:
        if arg in _MAVEN_FLAGS:
            continue
        if not arg.startswith("-"):
            run.goals.append(arg)
            continue
        if arg[:2] in {"-D", "-f", "-P", "-T"} and len(arg) > 2 and arg != "-fn":
            flag, value = arg[:2], arg[2:].removeprefix("=")
        else:
            flag, separator, value = arg.partition("=")
            if flag not in _MAVEN_OPTIONS:
                raise ValueError("unsupported Maven option")
            if not separator:
                value = next(remaining, "")
        if not value or value.startswith("-"):
            raise ValueError("missing Maven option value")
        if flag in {"-f", "--file"}:
            if run.pom:
                raise ValueError("multiple Maven project files")
            run.pom = value
        elif flag in {"-D", "--define"}:
            key, _, setting = value.partition("=")
            run.properties[key] = setting.lower()
        elif flag in {"-P", "--activate-profiles"}:
            run.profiles.update(value.split(","))
    return run


def _maven_pom_quality(pom: Path, run: _MavenRun) -> set[str]:
    """Read the project and explicitly selected profiles, without resolving external models."""
    with pom.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or b"<!DOCTYPE" in raw or b"\x00" in raw:
        return set()
    project = ET.fromstring(raw.decode("utf-8"))
    if project.tag not in ("project", "{http://maven.apache.org/POM/4.0.0}project"):
        return set()
    ns = project.tag.removesuffix("project")
    profiles = project.findall(f"{ns}profiles/{ns}profile")
    active = [profile for profile in profiles if profile.findtext(f"{ns}id") in run.profiles]
    defaults = ""
    properties: dict[str, str] = {}
    skipped: set[str] = set()
    for model in (project, *active):
        for key in (*_MAVEN_SKIP, "checkstyle.failOnViolation"):
            value = model.findtext(f"{ns}properties/{ns}{key}")
            if value is not None:
                properties[key] = value.strip().lower()
        builds = model.findall(f"{ns}build")
        if not builds:
            continue
        if len(builds) != 1:
            return set()
        build = builds[0]
        goals = build.findall(f"{ns}defaultGoal")
        if goals:
            if len(goals) != 1 or len(goals[0]):
                return set()
            defaults = goals[0].text or ""
        for plugin in build.findall(f"{ns}plugins/{ns}plugin"):
            group = plugin.findtext(f"{ns}groupId", "org.apache.maven.plugins")
            artifact = plugin.findtext(f"{ns}artifactId", "")
            skip = plugin.findtext(f"{ns}configuration/{ns}skip")
            if skip is not None and skip.strip().lower() != "false":
                skipped.update(
                    name
                    for name, coordinate in _MAVEN_LINTERS.items()
                    if coordinate == f"{group.strip()}:{artifact.strip()}"
                )

    # Maven's -D user properties override POM properties. Explicit plugin
    # configuration is separate and cannot be undone by a property alone.
    properties.update(run.properties)
    for key, tool in _MAVEN_SKIP.items():
        if properties.get(key, "false") != "false":
            skipped.add(tool)
    if properties.get("checkstyle.failOnViolation") == "false":
        skipped.add("checkstyle")
    selected = run.goals or ([] if "$" in defaults else defaults.split())
    return {
        name
        for name, plugin in _MAVEN_LINTERS.items()
        if name not in skipped
        and any(
            goal == f"{name}:check" or re.fullmatch(rf"{re.escape(plugin)}(?::[^:]+)?:check", goal)
            for goal in selected
        )
    }


def _maven_config(folder: Path, filename: str) -> list[str]:
    config = safe_path(folder, f".mvn/{filename}")
    if not config.is_file():
        return []
    if config.stat().st_size > 65536:
        raise ValueError("oversize Maven configuration")
    return shlex.split(config.read_text(encoding="utf-8"), comments=True)


def _maven_quality(root: Path, directory: str, command: list[str], env: dict[str, Any]) -> set[str]:
    try:
        if directory.startswith(("/", "\\", "~")) or "$" in directory:
            return set()
        folder = safe_path(root, directory)
        if command[0] == "./mvnw" and not safe_path(folder, "mvnw").is_file():
            return set()
        run = _maven_args(command[1:])
        if run.pom.startswith(("/", "\\", "~")):
            return set()
        pom = safe_path(folder, run.pom or "pom.xml")
        if run.pom and pom.is_dir():
            pom = safe_path(pom, "pom.xml")
        if not pom.is_file():
            return set()

        # The launcher searches from the selected project up to the first .mvn.
        boundary = root.resolve()
        base = next(
            parent
            for parent in pom.parents
            if parent == boundary or safe_path(parent, ".mvn").is_dir()
        )
        flags = _maven_config(base, "maven.config")
        flags.extend(shlex.split(str(env.get("MAVEN_ARGS", ""))))
        jvm = _maven_config(base, "jvm.config")
        for name in ("JAVA_TOOL_OPTIONS", "MAVEN_OPTS"):
            jvm.extend(shlex.split(str(env.get(name, ""))))
        flags.extend(opt for opt in jvm if opt.startswith("-D"))
        if any("$" in flag for flag in flags):
            return set()
        # Accept literal options only. Never infer goals or a different POM from
        # configuration text. An explicit CLI property wins over injected flags.
        injected = _maven_args(flags)
        if injected.goals or injected.pom:
            return set()
        run.profiles.update(injected.profiles)
        run.properties = injected.properties | run.properties
        return _maven_pom_quality(pom, run)
    except (OSError, ValueError, RuntimeError, ET.ParseError):
        return set()


def _run_directory(node: dict[str, Any], fallback: str) -> str:
    defaults = node.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    directory = run.get("working-directory", fallback) if isinstance(run, dict) else fallback
    return directory if isinstance(directory, str) else ""


def _literal_run(script: str) -> Iterator[list[str]]:
    """Follow direct commands only, without evaluating shell state or expansions."""
    if "<<" in script:
        return
    for line in script.replace("\\\n", " ").splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            return
        if not words:
            continue
        if words[0] in {"cd", "pushd", "popd", "exit", "export", "if", "for", "while", "case"}:
            return
        if any(re.search(r"[;&|`<>]", word) for word in words):
            return
        if words[0] in {"echo", "printf"}:
            continue
        if any("$" in word for word in words):
            return
        yield words


def _gradle_quality(args: list[str]) -> set[str]:
    if {"-m", "--dry-run", "help", "--task", "-h", "--help", "-v", "--version"}.intersection(args):
        return set()
    tasks: set[str] = set()
    excluded: set[str] = set()
    remaining = iter(args)
    for arg in remaining:
        if arg in {"-x", "--exclude-task"}:
            excluded.add(next(remaining, "").split(":")[-1])
        elif arg.startswith(("--exclude-task=", "-x")):
            excluded.add(arg.removeprefix("--exclude-task=").removeprefix("-x").split(":")[-1])
        elif not arg.startswith("-"):
            tasks.add(arg.split(":")[-1])
    checks = tasks - excluded
    return {
        name
        for name in _MAVEN_LINTERS
        if any(
            task.startswith(name) and (name != "spotless" or task.endswith("Check"))
            for task in checks
        )
    }


def _github_java_quality(root: Path, text: str) -> set[str]:
    """Read literal workflow commands without treating labels or comments as invocations."""
    from .ci_weakening import read_yaml

    result: set[str] = set()
    workflow = read_yaml(text)
    if not isinstance(workflow, dict) or not isinstance(workflow.get("jobs"), dict):
        return result
    for job in workflow["jobs"].values():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        default = _run_directory(job, _run_directory(workflow, "."))
        for step in job["steps"]:
            if not isinstance(step, dict):
                continue
            if any(
                re.fullmatch(r"(?:false|\$\{\{\s*false\s*\}\})", str(node.get("if", "")), re.I)
                or str(node.get("continue-on-error", "")).lower() == "true"
                for node in (job, step)
            ):
                continue
            if re.fullmatch(r"reviewdog/action-checkstyle@[\w./-]+", str(step.get("uses", ""))):
                result.add("checkstyle")
            if not isinstance(step.get("run"), str):
                continue
            directory = step.get("working-directory", default)
            if not isinstance(directory, str) or not directory:
                continue
            for words in _literal_run(step["run"]):
                if words[0] in {"mvn", "./mvnw"}:
                    # An injected goal may override the default or skip a check.
                    env: dict[str, Any] = {}
                    for node in (workflow, job, step):
                        if isinstance(node.get("env"), dict):
                            env.update(node["env"])
                    result.update(_maven_quality(root, directory, words, env))
                elif words[0] in {"gradle", "./gradlew"}:
                    result.update(_gradle_quality(words[1:]))
                elif (
                    words[0] == "checkstyle"
                    and len(words) > 1
                    and not {"-h", "--help", "-V", "--version"}.intersection(words)
                ):
                    result.add("checkstyle")
    return result


@dataclass(frozen=True)
class RepoModel:
    root: Path
    languages: tuple[str, ...]
    ci_systems: tuple[str, ...]
    ci_files: tuple[str, ...]
    package_managers: tuple[str, ...]
    security_tools: tuple[str, ...]
    ci_security_evidence: tuple[str, ...]
    quality_commands: tuple[str, ...]
    test_suites: tuple[TestSuite, ...]
    file_count: int
    python_sources: bool
    surface: Mapping[str, Any] = field(repr=False, compare=False, default_factory=dict)
    check_scripts: tuple[CheckScript, ...] = ()

    @property
    def has_python(self) -> bool:
        return "python" in self.languages or self.python_sources

    @property
    def other_languages(self) -> tuple[str, ...]:
        return tuple(language for language in self.languages if language != "python")

    def _ci_mentions(self, tools: tuple[str, ...], *, quality: bool = False) -> set[str]:
        found: set[str] = set()
        for rel in self.ci_files:
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            lower = text.lower()
            mentioned = {tool for tool in tools if tool in lower}
            if (
                quality
                and rel.startswith(".github/workflows/")
                and (
                    "mvn" in lower
                    or ("run:" in lower and mentioned.intersection(_MAVEN_LINTERS))
                    or "action-checkstyle@" in lower
                    or any(f"{name}:" in lower for name in _MAVEN_LINTERS)
                    or ("maven" in self.package_managers and mentioned.intersection(_MAVEN_LINTERS))
                )
            ):
                mentioned.difference_update(_MAVEN_LINTERS)
                mentioned.update(_github_java_quality(self.root, text))
            found.update(mentioned)
        return found

    def ci_quality_tools(self) -> tuple[str, ...]:
        """Lint and format tools a CI file invokes."""

        return tuple(sorted(self._ci_mentions(CI_QUALITY_TOOLS, quality=True)))

    def ci_security_tools(self) -> tuple[str, ...]:
        """Security scanners a CI file invokes, by discovery evidence or by name."""

        return tuple(sorted(set(self.ci_security_evidence) | self._ci_mentions(CI_SECURITY_TOOLS)))

    def needs_suite_isolation(self) -> bool:
        return len(self.test_suites) > 1 or any(
            s.working_directory != "." for s in self.test_suites
        )

    def nested_python_suites(self) -> tuple[TestSuite, ...]:
        """Each nested pytest project has its own working directory and configuration."""
        return tuple(
            suite
            for suite in self.test_suites
            if suite.ecosystem == "python" and suite.working_directory != "."
        )

    def non_python_suites(self) -> tuple[TestSuite, ...]:
        return tuple(suite for suite in self.test_suites if suite.ecosystem != "python")

    def size(self) -> str:
        if self.file_count >= 2000:
            return "large"
        if self.file_count >= 200:
            return "medium"
        return "small"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "languages": list(self.languages),
            "ci_systems": list(self.ci_systems),
            "ci_files": list(self.ci_files),
            "package_managers": list(self.package_managers),
            "security_tools": list(self.security_tools),
            "ci_quality_tools": list(self.ci_quality_tools()),
            "ci_security_tools": list(self.ci_security_tools()),
            "quality_commands": list(self.quality_commands),
            "test_suites": [suite.to_dict() for suite in self.test_suites],
            "check_scripts": [check.to_dict() for check in self.check_scripts],
            "file_count": self.file_count,
            "size": self.size(),
            "has_python": self.has_python,
        }


def _names(items: Any) -> tuple[str, ...]:
    if not isinstance(items, list):
        return ()
    return tuple(
        sorted({str(item["name"]) for item in items if isinstance(item, dict) and item.get("name")})
    )


def _files_of(items: Any) -> tuple[str, ...]:
    if not isinstance(items, list):
        return ()
    return tuple(
        sorted(
            {
                str(path)
                for item in items
                if isinstance(item, dict)
                for path in (item.get("files") or item.get("evidence") or [])
            }
        )
    )


def _ci_security_tools(items: Any, ci_files: tuple[str, ...]) -> tuple[str, ...]:
    """Security tools with evidence in a CI file, so CI is what runs them."""

    if not isinstance(items, list):
        return ()
    ci = set(ci_files)
    return tuple(
        sorted(
            {
                str(item["name"])
                for item in items
                if isinstance(item, dict)
                and item.get("name")
                and ci.intersection(
                    str(path) for path in (item.get("evidence") or item.get("files") or [])
                )
            }
        )
    )


def _test_suites(commands: list[Any], languages: tuple[str, ...]) -> tuple[TestSuite, ...]:
    grouped: dict[tuple[str, str], dict[str, list[str]]] = {}
    evidence: dict[tuple[str, str], set[str]] = {}
    for item in commands:
        if not isinstance(item, dict):
            continue
        surface = str(item.get("surface") or "")
        stage = str(item.get("purpose") or "")
        command = str(item.get("command") or "").strip()
        if (
            not command
            or surface in CI_SURFACES
            or surface not in languages
            or stage not in SUITE_STAGES
            or item.get("confidence") not in _TRUSTED_CONFIDENCE
        ):
            continue
        raw_source = item.get("source")
        source: dict[str, Any] = raw_source if isinstance(raw_source, dict) else {}
        working_directory = PurePosixPath(str(source.get("working_directory") or ".")).as_posix()
        if working_directory.startswith("/") or ".." in PurePosixPath(working_directory).parts:
            continue  # a suite runs inside the repository or not at all
        key = (surface, working_directory)
        stages = grouped.setdefault(key, {})
        if command not in stages.setdefault(stage, []):
            stages[stage].append(command)
        evidence.setdefault(key, set()).update(str(path) for path in item.get("evidence") or [])
    suites = []
    for (surface, working_directory), stages in sorted(grouped.items()):
        if "test" not in stages:
            continue
        chain = tuple(command for stage in SUITE_STAGES for command in stages.get(stage, []))
        suites.append(
            TestSuite(
                ecosystem=surface,
                working_directory=working_directory,
                commands=chain,
                evidence=tuple(sorted(evidence.get((surface, working_directory), ()))),
            )
        )
    return tuple(suites)


_CARGO_FUZZ = re.compile(r"^\s*cargo-fuzz\s*=\s*true\b", re.MULTILINE)


def _without_placeholders(root: Path, suites: tuple[TestSuite, ...]) -> tuple[TestSuite, ...]:
    """Leave out what only looks like a test suite: a JavaScript workspace whose test script is
    npm's placeholder (`echo "Error: no test specified" && exit 1`), which has no tests and only
    fails, and a cargo-fuzz crate (`[package.metadata] cargo-fuzz = true`), whose fuzz targets
    `cargo test` does not run."""

    def placeholder(suite: TestSuite) -> bool:
        if suite.ecosystem == "rust":
            try:
                manifest = (root / suite.working_directory / "Cargo.toml").read_text(
                    encoding="utf-8"
                )
            except (OSError, ValueError):
                return False
            return bool(_CARGO_FUZZ.search(manifest))
        if suite.ecosystem != "javascript_typescript":
            return False
        try:
            package = json.loads(
                (root / suite.working_directory / "package.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return False
        scripts = package.get("scripts") if isinstance(package, dict) else None
        test = scripts.get("test") if isinstance(scripts, dict) else None
        return isinstance(test, str) and "no test specified" in test

    return tuple(suite for suite in suites if not placeholder(suite))


def _node_runner(root: Path, workspace: str, manifest: Mapping[str, Any]) -> str:
    """The package manager a workspace runs its scripts with: its `packageManager`, else the
    lockfile in the workspace or the nearest folder above it in the repository, else npm."""

    declared = str(manifest.get("packageManager") or "").split("@", 1)[0].strip()
    if declared in {"npm", "pnpm", "yarn", "bun"}:
        return declared
    parts = PurePosixPath(workspace).parts if workspace != "." else ()
    for depth in range(len(parts), -1, -1):
        folder = root.joinpath(*parts[:depth])
        for lockfile, runner in _LOCKFILES:
            if (folder / lockfile).is_file():
                return runner
    return "npm"


def _changes_files(name: str, scripts: Mapping[str, str], seen: set[str]) -> bool:
    """Whether a script, or a script it runs, changes files or never ends."""

    if name in seen:
        return False
    seen.add(name)
    body = scripts.get(name, "")
    if _NOT_A_CHECK.search(body):
        return True
    called = [match["name"] for match in _SCRIPT_CALL.finditer(body)]
    for match in _SCRIPT_RUNNER.finditer(body):
        for pattern in match["names"].split():
            if not pattern.startswith("-"):
                called.extend(fnmatch.filter(scripts, pattern))
    return any(_changes_files(other, scripts, seen) for other in called if other in scripts)


def _package_scripts(manifest: Mapping[str, Any]) -> dict[str, str]:
    scripts = manifest.get("scripts")
    if not isinstance(scripts, dict):
        return {}
    return {str(name): str(body) for name, body in scripts.items() if str(body).strip()}


def _check_scripts(root: Path, surface: Mapping[str, Any]) -> tuple[CheckScript, ...]:
    """Each JavaScript/TypeScript workspace's own lint, format and type-check scripts."""

    manifests: set[str] = set()
    for item in surface.get("detected_languages") or []:
        if isinstance(item, dict) and item.get("name") == "javascript_typescript":
            manifests.update(
                str(path)
                for path in item.get("evidence") or []
                if PurePosixPath(str(path)).name == "package.json"
            )
    checks: list[CheckScript] = []
    for manifest_path in sorted(manifests):
        workspace = PurePosixPath(manifest_path).parent.as_posix()
        try:
            manifest = json.loads((root / manifest_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        scripts = _package_scripts(manifest)
        runner = _node_runner(root, workspace, manifest)
        for kind, names in CHECK_SCRIPT_NAMES.items():
            name = next(
                (
                    name
                    for name in names
                    if name in scripts and not _changes_files(name, scripts, set())
                ),
                None,
            )
            if name is None:
                continue
            checks.append(
                CheckScript(
                    kind=kind,
                    ecosystem="javascript_typescript",
                    working_directory=workspace,
                    script=name,
                    command=f"{runner} run {name}",
                    evidence=(manifest_path,),
                )
            )
    return tuple(checks)


_GOLANGCI_CONFIGS = (".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json")


def _clippy_checks(root: Path, runs: Sequence[CargoRun]) -> tuple[CheckScript, ...]:
    """clippy as the CI runs it: one check for each distinct clippy run of the CI (its folder,
    its targets, its lint flags and its RUSTFLAGS), on every toolchain the CI runs it on. Each
    run lints code another may not (the tests, another crate, the code behind a feature), and
    the CI fails when any of them does. Without one, a `clippy.toml` asks for
    `cargo clippy --all-targets` (warnings then fail nothing)."""

    from .rust_ci import flag_words, merged_toolchains

    clippy = [run for run in runs if run.subcommand == "clippy"]
    if not clippy:
        if (root / "clippy.toml").is_file() or (root / ".clippy.toml").is_file():
            return (CheckScript(kind="lint", ecosystem="rust", working_directory=".",
                                script="cargo clippy", command="cargo clippy --all-targets",
                                evidence=("clippy.toml",)),)  # fmt: skip
        return ()
    same: dict[tuple[str, str, tuple[tuple[str, str], ...]], list[CargoRun]] = {}
    for run in clippy:
        words = ["cargo", "clippy", *run.args]
        if run.lints:
            words += ["--", *flag_words(run.lints)]
        folder = run.folder if run.folder and (root / run.folder).is_dir() else "."
        same.setdefault((folder, shlex.join(words), run.env()), []).append(run)
    checks: list[CheckScript] = []
    for (folder, command, env), found in same.items():
        checks.append(
            CheckScript(
                kind="lint",
                ecosystem="rust",
                working_directory=folder,
                script="cargo clippy",
                command=command,
                evidence=tuple(dict.fromkeys(run.source for run in found)),
                env=env,
                env_from=found[0].source if env else "",
                toolchains=merged_toolchains(run.toolchains for run in found),
                variant=1 + sum(check.working_directory == folder for check in checks),
            )
        )
    return tuple(checks)


def cargo_manifest(root: Path, suite: TestSuite) -> dict[str, Any]:
    """Read Cargo's own manifest, including its optional UTF-8 byte order mark."""
    folder = safe_path(root, suite.working_directory)
    if folder != root.resolve() / suite.working_directory:
        raise ValueError("redirected Cargo directory")
    manifest = safe_path(folder, "Cargo.toml")
    return _toml_loads(manifest.read_text(encoding="utf-8-sig"))


def _include_workspace_members(root: Path, suite: TestSuite) -> TestSuite:
    """A nonvirtual root or default-members can omit even a declared member."""
    if (
        suite.commands != ("cargo test",)
        or suite.rust_test_selection
        or suite.unresolved_rust_workspace
    ):
        return suite
    try:
        manifest = cargo_manifest(root, suite)
    except (ValueError, OSError, RuntimeError):
        return suite  # Cargo itself reports the manifest problem.
    workspace = manifest.get("workspace")
    if isinstance(workspace, dict) and (
        "default-members" in workspace or ("package" in manifest and workspace.get("members"))
    ):
        return replace(suite, commands=(*suite.commands, "cargo test --workspace"))
    return suite


def _with_ci_rustflags(
    root: Path, suites: tuple[TestSuite, ...], runs: Sequence[CargoRun]
) -> tuple[TestSuite, ...]:
    """Each Rust suite with the RUSTFLAGS of the CI's strictest test run in its folder, and the
    toolchains the CI's test runs there run on (none when one runs on the CI's default)."""

    from .rust_ci import CargoRun, merged_toolchains

    tests = [run for run in runs if run.subcommand == "test"]
    out: list[TestSuite] = []
    for suite in suites:
        mine = [run for run in tests if run.folder == suite.working_directory]
        if suite.ecosystem != "rust" or not mine:
            out.append(suite)
            continue
        # With a nonvirtual workspace, plain cargo test defaults to the root
        # package. Members can sit under tests/ and have no separate suite.
        commands = suite.commands if any(run.workspace == "none" for run in mine) else ()
        if any(run.workspace == "all" for run in mine):
            commands = (*commands, "cargo test --workspace")
        suite = replace(
            suite,
            commands=commands,
            unresolved_rust_workspace=next(
                (run.source for run in mine if run.workspace == "unresolved"), ""
            ),
            toolchains=merged_toolchains(run.toolchains for run in mine),
            rust_test_selection=next(
                (run.test_selection for run in mine if run.test_selection), ""
            ),
        )
        flagged = [run for run in mine if run.rustflags]
        if flagged:
            run = max(flagged, key=CargoRun.strictness)
            suite = replace(suite, env=run.env(), env_from=run.source)
        out.append(suite)
    return tuple(_include_workspace_members(root, s) if s.ecosystem == "rust" else s for s in out)


def _ci_text(root: Path, ci_files: tuple[str, ...]) -> str:
    texts = []
    for rel in ci_files:
        try:
            texts.append((root / rel).read_text(encoding="utf-8", errors="ignore").lower())
        except OSError:
            continue
    return "\n".join(texts)


def _native_lint_checks(
    root: Path,
    languages: tuple[str, ...],
    ci_files: tuple[str, ...],
    rust_runs: Sequence[CargoRun] = (),
) -> tuple[CheckScript, ...]:
    """Go's and Rust's linters, when the project lints with them (gate fast runs the
    repository's own checks, never one it did not choose).

    Go: `go vet ./...` when a CI file runs `go vet` or `golangci-lint`, or a `.golangci.*`
    config exists; go vet ships with Go, and golangci-lint runs it by default. Rust: clippy as
    the CI runs it (`_clippy_checks`, one check per distinct clippy run of the CI), with its
    targets, its lint flags (`-- -D warnings`, `-Dclippy::pedantic`) and its RUSTFLAGS, or
    `cargo clippy --all-targets` when only a `clippy.toml` asks for clippy."""

    text = _ci_text(root, ci_files)
    checks: list[CheckScript] = []
    if "go" in languages and (root / "go.mod").is_file():
        configs = [name for name in _GOLANGCI_CONFIGS if (root / name).is_file()]
        if configs or "go vet" in text or "golangci-lint" in text:
            checks.append(CheckScript(kind="lint", ecosystem="go", working_directory=".",
                                      script="go vet", command="go vet ./...",
                                      evidence=tuple(configs) or ci_files))  # fmt: skip
    if "rust" in languages and (root / "Cargo.toml").is_file():
        checks.extend(_clippy_checks(root, rust_runs))
    return tuple(checks)


def _python_sources(files: tuple[str, ...]) -> bool:
    for path in files:
        if not path.endswith(".py"):
            continue
        if "/" not in path or path.split("/", 1)[0] in _PYTHON_TEST_DIRS:
            return True
    return False


def build_repo_model(root: str | Path = ".") -> RepoModel:
    """Discover the repository once and return the shared model."""

    repo_root = Path(root)
    with shared_walk():
        surface = discover_adoption_surface(repo_root)
        files = walk_files(repo_root)
    languages = _names(surface.get("detected_languages"))
    commands = surface.get("recommended_proof_commands")
    command_items = commands if isinstance(commands, list) else []
    quality = tuple(
        sorted(
            {
                str(item.get("command"))
                for item in command_items
                if isinstance(item, dict) and item.get("purpose") in {"quality", "lint"}
            }
        )
    )
    ci_files = _files_of(surface.get("ci_systems"))
    # What the CI asks of rustc and clippy: its RUSTFLAGS and its clippy lint flags (read only
    # for a Rust project, so no other one pays for loading the reader).
    rust_runs: tuple[CargoRun, ...] = ()
    if "rust" in languages:
        from .rust_ci import ci_runs

        rust_runs = ci_runs(repo_root, ci_files)
    suites = _with_ci_rustflags(
        repo_root,
        _without_placeholders(repo_root, _test_suites(command_items, languages)),
        rust_runs,
    )
    # Gate and Doctor also run conventional root tests without any manifest.
    # In a mixed tree, keep these tests in the shared order-check inventory.
    if suites and not any(s.ecosystem == "python" and s.working_directory == "." for s in suites):
        tests = tuple(
            path
            for path in files
            if ("/" not in path or path.partition("/")[0] in _PYTHON_TEST_DIRS)
            and (fnmatch.fnmatch(path.rsplit("/", 1)[-1], "test_*.py") or path.endswith("_test.py"))
        )
        if tests:
            suites = (TestSuite("python", ".", ("python -m pytest -q",), tests), *suites)
            languages = tuple(sorted({*languages, "python"}))
    return RepoModel(
        root=repo_root,
        languages=languages,
        ci_systems=_names(surface.get("ci_systems")),
        ci_files=ci_files,
        package_managers=_names(surface.get("package_managers")),
        security_tools=_names(surface.get("security_tools")),
        ci_security_evidence=_ci_security_tools(surface.get("security_tools"), ci_files),
        quality_commands=quality,
        test_suites=suites,
        file_count=len(files),
        python_sources=_python_sources(files),
        surface=surface,
        check_scripts=(
            *_check_scripts(repo_root, surface),
            *_native_lint_checks(repo_root, languages, ci_files, rust_runs),
        ),
    )
