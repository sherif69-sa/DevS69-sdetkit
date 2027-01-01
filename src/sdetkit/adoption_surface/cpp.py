from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sdetkit.adoption_surface import _base
from sdetkit.adoption_surface import core as _core
from sdetkit.security import safe_path

_BUILD_FILES = (
    "CMakeLists.txt",
    "CMakePresets.json",
    "CTestTestfile.cmake",
    "meson.build",
    "meson_options.txt",
)
_CPP_PATTERNS = ("*.cpp", "*.cc", "*.cxx", "*.hpp", "*.hh", "*.hxx")
_COMMAND_PATTERNS = ("*.sh", "*.ps1", "*.cmd", "*.bat")
_NAMED_COMMAND_FILES = ("Makefile", "Taskfile.yml", "Taskfile.yaml", "justfile", "Justfile")
_IGNORED_PARTS = {
    ".cache",
    ".git",
    ".venv",
    "_build",
    "build",
    "deps",
    "dist",
    "external",
    "extern",
    "fixtures",
    "node_modules",
    "out",
    "site",
    "subprojects",
    "third-party",
    "third_party",
    "vendor",
    "vendors",
    "vcpkg_installed",
}
_IGNORED_PREFIXES = ("cmake-build-",)
_CPP_COMMAND_RE = re.compile(r"(?<![\w.-])(?P<command>(?:cmake|ctest|meson|ninja)\s+.+)$", re.I)
_PRESET_RE = re.compile(r"--preset(?:=|\s+)(?P<name>[^\s'\";,]+)", re.I)
_DYNAMIC_TOKENS = ("$", "`", "$(", "${", "<<", ">>", "{{", "}}", "&&", "||", ";", "|")


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_ignored(relative: str) -> bool:
    for part in Path(relative).parts:
        lowered = part.lower()
        if lowered in _IGNORED_PARTS or any(
            lowered.startswith(prefix) for prefix in _IGNORED_PREFIXES
        ):
            return True
    return False


def _owned_named_files(root: Path, name: str) -> list[str]:
    return [path for path in _core.walk_matching(root, name) if not _is_ignored(path)]


def _owned_pattern_files(root: Path, pattern: str) -> list[str]:
    return [path for path in _core.walk_matching(root, pattern) if not _is_ignored(path)]


def _workspace_directory(path: str) -> str:
    parent = Path(path).parent.as_posix()
    return parent if parent else "."


def _is_ancestor_workspace(ancestor: str, candidate: str) -> bool:
    if ancestor == ".":
        return candidate != "."
    ancestor_parts = Path(ancestor).parts
    candidate_parts = Path(candidate).parts
    return (
        len(candidate_parts) > len(ancestor_parts)
        and candidate_parts[: len(ancestor_parts)] == ancestor_parts
    )


def _workspace_manifests(manifests: list[str]) -> dict[str, list[str]]:
    files_by_directory: dict[str, list[str]] = {}
    for path in manifests:
        files_by_directory.setdefault(_workspace_directory(path), []).append(path)

    workspaces: dict[str, list[str]] = {}
    for directory in sorted(files_by_directory, key=lambda value: (len(Path(value).parts), value)):
        files = sorted(files_by_directory[directory])
        has_explicit_preset = any(Path(path).name == "CMakePresets.json" for path in files)
        ancestor = next(
            (
                value
                for value in sorted(
                    workspaces, key=lambda item: len(Path(item).parts), reverse=True
                )
                if _is_ancestor_workspace(value, directory)
            ),
            None,
        )
        if ancestor is not None and not has_explicit_preset:
            workspaces[ancestor].extend(files)
            continue
        workspaces[directory] = files

    return {workspace: sorted(set(files)) for workspace, files in workspaces.items()}


def _source(file: str, workspace: str, **fields: str) -> dict[str, str]:
    return {
        "scope": "repository_root" if workspace == "." else "nested_workspace",
        "file": file,
        "working_directory": workspace,
        **fields,
    }


def _add_proof_command(
    payload: dict[str, Any],
    *,
    command: str,
    confidence: str,
    purpose: str,
    file: str,
    workspace: str,
    source_fields: dict[str, str] | None = None,
) -> None:
    source = _source(file, workspace, **(source_fields or {}))
    for existing in payload["recommended_proof_commands"]:
        existing_source = existing.get("source")
        if not isinstance(existing_source, dict):
            continue
        if (
            existing.get("surface") == "cpp"
            and existing.get("command") == command
            and existing_source.get("working_directory") == workspace
        ):
            return

    payload["recommended_proof_commands"].append(
        {
            "surface": "cpp",
            "command": command,
            "confidence": confidence,
            "purpose": purpose,
            "executes_untrusted_code": True,
            "auto_run_allowed": False,
            "evidence": [file],
            "source": source,
        }
    )

    if purpose == "test":
        runner = "ctest" if command.lower().startswith("ctest ") else "meson_test"
        _base._merge_named_list(
            payload["test_runners"],
            runner,
            list_field="commands",
            values=[command],
            confidence="high" if confidence == "high" else "medium",
        )


def _preset_entries(payload: dict[str, Any], key: str) -> tuple[list[dict[str, Any]], bool]:
    raw = payload.get(key)
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        return [], True
    entries = [item for item in raw if isinstance(item, dict)]
    return entries, len(entries) != len(raw)


def _dynamic_name(name: str) -> bool:
    return not name or any(token in name for token in _DYNAMIC_TOKENS)


def _extend_cmake_presets(
    payload: dict[str, Any],
    *,
    root: Path,
    path: str,
    workspace: str,
) -> set[str]:
    document = _core._read_json(root, path)
    if not document:
        payload["review_first_unknowns"].append(
            f"CMake preset file {path} is malformed and was not used for proof commands"
        )
        return set()

    commands: set[str] = set()
    kinds = (
        ("configurePresets", "configure", "cmake --preset {name}"),
        ("buildPresets", "build", "cmake --build --preset {name}"),
        ("testPresets", "test", "ctest --preset {name}"),
    )
    for key, purpose, template in kinds:
        entries, malformed = _preset_entries(document, key)
        if malformed:
            payload["review_first_unknowns"].append(
                f"CMake preset file {path} has malformed {key} entries that were not guessed"
            )
        for entry in entries:
            if entry.get("hidden") is True:
                continue
            name = str(entry.get("name", "")).strip()
            if _dynamic_name(name):
                payload["review_first_unknowns"].append(
                    f"CMake preset file {path} has unnamed or dynamic {key} entry that was not guessed"
                )
                continue
            command = template.format(name=name)
            _add_proof_command(
                payload,
                command=command,
                confidence="high",
                purpose=purpose,
                file=path,
                workspace=workspace,
                source_fields={"preset_kind": key, "preset_name": name},
            )
            commands.add(command)
    return commands


def _command_purpose(command: str) -> str:
    normalized = " ".join(command.lower().split())
    if normalized.startswith("ctest ") or normalized.startswith("meson test "):
        return "test"
    if normalized.startswith("ninja test"):
        return "test"
    if normalized.startswith("cmake --build ") or normalized.startswith("cmake --install "):
        return "build"
    if normalized.startswith("meson compile ") or normalized.startswith("ninja "):
        return "build"
    if normalized.startswith("cmake --preset ") or normalized.startswith("cmake -s "):
        return "configure"
    if normalized.startswith("meson setup "):
        return "configure"
    return "unknown"


def _literal_cpp_command(raw_line: str) -> tuple[str, str]:
    stripped = raw_line.strip()
    if not stripped or stripped.startswith(("#", "//")):
        return "", ""

    match = _CPP_COMMAND_RE.search(stripped)
    if match is None:
        return "", ""
    prefix = stripped[: match.start()].lower()
    if "echo " in prefix or "print(" in prefix:
        return "", ""

    command = match.group("command").strip().rstrip("'\"},]")
    if " #" in command:
        command = command.split(" #", 1)[0].rstrip()
    normalized = command.lower()
    if "--version" in normalized or "--help" in normalized:
        return "", ""
    if any(token in command for token in _DYNAMIC_TOKENS):
        return "", "dynamic"
    purpose = _command_purpose(command)
    return (command, purpose) if purpose != "unknown" else ("", "unsupported")


def _command_files(root: Path) -> list[str]:
    files = set(_core._workflow_files(root) + _core._owned_script_files(root))
    for path in (".gitlab-ci.yml", "Jenkinsfile", ".circleci/config.yml", ".circleci/config.yaml"):
        if _core._file(root, path):
            files.add(path)
    for name in _NAMED_COMMAND_FILES:
        files.update(_owned_named_files(root, name))
    for pattern in _COMMAND_PATTERNS:
        files.update(_owned_pattern_files(root, pattern))
    return sorted(path for path in files if not _is_ignored(path))


def _workspace_for_source(path: str, workspaces: dict[str, list[str]]) -> str:
    source_parts = Path(path).parts
    candidates = [
        workspace
        for workspace in workspaces
        if workspace != "." and source_parts[: len(Path(workspace).parts)] == Path(workspace).parts
    ]
    if not candidates:
        return "."
    return max(candidates, key=lambda value: len(Path(value).parts))


def _preset_workspace(command: str, presets: dict[str, set[str]]) -> str | None:
    match = _PRESET_RE.search(command)
    if match is None:
        return None
    candidates = presets.get(match.group("name"), set())
    return next(iter(candidates)) if len(candidates) == 1 else None


def _run_directory(node: dict[str, Any], inherited: object) -> object:
    defaults = node.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    return run.get("working-directory", inherited) if isinstance(run, dict) else inherited


def _workflow_runs(text: str) -> Iterator[tuple[str, object]]:
    """Read whole Actions steps. The directory may follow run or come from a default."""
    from sdetkit.ci_weakening import read_yaml

    workflow = read_yaml(text)
    if not isinstance(workflow, dict) or not isinstance(workflow.get("jobs"), dict):
        yield "", ""
        return
    for job in workflow["jobs"].values():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        default = _run_directory(job, _run_directory(workflow, None))
        for step in job["steps"]:
            if not isinstance(step, dict) or not isinstance(step.get("run"), str):
                continue
            directory = step.get("working-directory", default)
            for line in step["run"].splitlines():
                if re.match(r"\s*(?:cd|pushd|popd)\b", line):
                    directory = ""  # later commands may be in a different directory
                if re.match(r"\s*(?:cmake|ctest)(?:\s|$)", line, re.I):
                    yield line.strip(), directory
                elif _literal_cpp_command(line)[1] and re.search(
                    r"\b(?:cmake|ctest)\b", line, re.I
                ):
                    yield "", ""  # wrapped or compound commands cannot be scoped reliably


def _literal_directory(root: Path, directory: object) -> Path:
    if (
        not isinstance(directory, str)
        or not re.fullmatch(r"[\w. +/-]+", directory)
        or directory.startswith(("/", "-"))
    ):
        raise ValueError("Expected a literal relative workflow directory")
    safe_path(root, directory)
    return Path(directory)


def _scoped_ctest(
    words: list[str], root: Path, folder: Path, workspaces: dict[str, list[str]]
) -> tuple[str, str]:
    """Keep CTest in its configure/build suite, even before the build directory exists."""
    target = folder
    if "--test-dir" in words:
        index = words.index("--test-dir") + 1
        if index == len(words) or words.count("--test-dir") != 1 or not words[index]:
            raise ValueError("Expected one CTest directory")
        target = _literal_directory(root, (folder / words[index]).as_posix())
    if _PRESET_RE.search(shlex.join(words)) or "--build-and-test" in words:
        # Presets and build-and-test paths are relative to the invocation directory.
        return shlex.join(words), folder.as_posix()

    workspace = _workspace_for_source(folder.as_posix(), workspaces)
    relative = target.relative_to(workspace).as_posix()
    if "--test-dir" in words:
        words[index] = relative
    elif relative != "." or len(words) == 1:
        words[1:1] = ["--test-dir", relative]
    return shlex.join(words), workspace


def configure_directory(words: list[str], root: Path, folder: Path) -> Path | None:
    """Validate literal configure steps in any flag order, excluding other modes like -E."""
    if len(words) < 5 or words[0] != "cmake" or words[1] not in {"-B", "-G", "-S"}:
        return None
    options = iter(words[1:])
    seen: set[str] = set()
    for flag in options:
        if re.fullmatch(r"-D\w+(?::BOOL|:STRING)?=[\w.+-]+", flag):
            continue
        value = next(options, "")
        if not value or value.startswith("-") or flag in seen or flag not in {"-G", "-S", "-B"}:
            return None
        if flag in {"-S", "-B"}:
            try:
                _literal_directory(root, (folder / value).as_posix())
            except (ValueError, OSError, RuntimeError):
                return None
        seen.add(flag)
    if {"-B", "-S"} <= seen:
        return folder / words[words.index("-B") + 1]
    return None


def _cmake_step(words: list[str], root: Path, folder: Path) -> str:
    """Never fall back to string-prefix detection after a failed path check."""
    if configure_directory(words, root, folder) is not None:
        return "configure"
    if words[1:2] == ["--preset"]:
        return "configure" if len(words) == 3 else "unresolved_ctest"
    if words[1:3] == ["--build", "--preset"]:
        return "build" if len(words) == 4 else "unresolved_ctest"
    if len(words) >= 3 and words[1] == "--build":
        try:
            _literal_directory(root, (folder / words[2]).as_posix())
        except (ValueError, OSError, RuntimeError):
            return "unresolved_ctest"
        return "build"
    return "unresolved_ctest"


def _fresh_presets(folder: Path) -> bool:
    """Resolve only direct configure presets with a literal, unused binary directory."""
    presets = _core._read_json(folder, "CMakePresets.json")
    if "include" in presets or (folder / "CMakeUserPresets.json").exists():
        return False
    configs, invalid = _preset_entries(presets, "configurePresets")
    if not configs or invalid:
        return False
    for config in configs:
        binary = config.get("binaryDir")
        if "inherits" in config or not isinstance(binary, str):
            return False
        path = _literal_directory(folder, binary.removeprefix("${sourceDir}/"))
        if (folder / path).exists():
            return False
    return True


def verified_ctest_paths(folder: Path, commands: list[list[str]]) -> bool:
    """Apply workflow path rules to commands from scripts as well, before execution."""
    preset = False
    try:
        for argv in commands:
            command = argv[0].lower().removesuffix(".exe")
            if command == "cmake" and _cmake_step(argv, folder, Path(".")) == "unresolved_ctest":
                return False
            if command == "ctest":
                if "--build-and-test" in argv or ("--test-dir" in argv and "--preset" in argv):
                    return False
                _scoped_ctest(argv.copy(), folder, Path("."), {})
                for i, arg in enumerate(argv):
                    flag, sep, inline = arg.partition("=")
                    if flag in {"-O", "--output-log", "--output-junit"}:
                        if not sep and i + 1 == len(argv):
                            return False
                        _literal_directory(folder, inline if sep else argv[i + 1])
            if any(arg.startswith(("--test-dir=", "--preset=")) for arg in argv):
                return False
            preset |= "--preset" in argv
        return not preset or _fresh_presets(folder)
    except (ValueError, OSError, RuntimeError):
        return False


def _workflow_commands(
    root: Path, text: str, workspaces: dict[str, list[str]]
) -> Iterator[tuple[str, str, str | None]]:
    # A CMake step can establish a separate workspace even without a named preset.
    # Resolve all such steps before matching CTest directories to them.
    scoped = workspaces.copy()
    tests: list[tuple[list[str], Path, bool]] = []
    for line, directory in _workflow_runs(text):
        if "--version" in line or "--help" in line:
            continue
        if not line:
            yield "", "unresolved_ctest", None
            continue
        is_ctest = line.split()[0].lower() == "ctest"
        # A regex end anchor in a test selector is not a variable expansion.
        if _dynamic_name(re.sub(r"""\$(?=['"\s]|$)""", "", line)):
            yield "", "unresolved_ctest" if is_ctest else "dynamic", None
            continue
        try:
            words = shlex.split(line, comments=True)
            folder = _literal_directory(root, directory if directory is not None else ".")
        except (ValueError, OSError, RuntimeError):
            yield "", "unresolved_ctest" if is_ctest else "directory", None
            continue
        if words[0].lower() == "ctest":
            tests.append((words, folder, directory is not None))
            continue
        purpose = _cmake_step(words, root, folder)
        if purpose == "unresolved_ctest":
            yield "", purpose, None
            continue
        workspace = folder.as_posix() if directory is not None else None
        if workspace:
            scoped.setdefault(workspace, [])
        yield shlex.join(words), purpose, workspace

    for words, folder, explicit in tests:
        try:
            command, workspace = _scoped_ctest(words, root, folder, scoped)
        except (ValueError, OSError, RuntimeError):
            yield "", "unresolved_ctest", None
        else:
            yield command, "test", workspace if explicit else None


def _literal_commands(
    root: Path, path: str, workspaces: dict[str, list[str]]
) -> Iterator[tuple[str, str, str | None]]:
    text = _core._read_text(root, path)
    scoped = path.startswith(".github/workflows/") and "ctest" in text.lower()
    for raw_line in text.splitlines():
        if scoped:
            match = _CPP_COMMAND_RE.search(raw_line)
            if match and match.group("command").lower().startswith(("cmake", "ctest")):
                continue  # never also run these commands from the repository root
        command, purpose = _literal_cpp_command(raw_line)
        yield command, purpose, None
    if scoped:
        yield from _workflow_commands(root, text, workspaces)


def _extend_literal_commands(
    payload: dict[str, Any],
    *,
    root: Path,
    workspaces: dict[str, list[str]],
    preset_workspaces: dict[str, set[str]],
) -> set[str]:
    evidence: set[str] = set()
    for path in _command_files(root):
        for command, classification, directory in _literal_commands(root, path, workspaces):
            if classification in {"unresolved_ctest", "directory"}:
                if classification == "unresolved_ctest":
                    missing = payload.setdefault("unresolved_ctest_workflows", [])
                    if path not in missing:
                        missing.append(path)
                payload["review_first_unknowns"].append(
                    f"Could not safely resolve a CMake/CTest command and its working-directory in {path}"
                )
                evidence.add(path)
                continue
            if classification == "dynamic":
                payload["review_first_unknowns"].append(
                    f"C++ command in {path} is dynamic or compound and was not guessed"
                )
                evidence.add(path)
                continue
            if classification == "unsupported":
                payload["review_first_unknowns"].append(
                    f"C++ command in {path} has unsupported purpose and was not guessed"
                )
                evidence.add(path)
                continue
            if not command:
                continue

            workspace = (
                directory
                or _preset_workspace(command, preset_workspaces)
                or _workspace_for_source(path, workspaces)
            )
            _add_proof_command(
                payload,
                command=command,
                confidence="medium",
                purpose=classification,
                file=path,
                workspace=workspace,
            )
            evidence.add(path)
    return evidence


def extend_cpp(payload: dict[str, Any], root: Path) -> None:
    manifests = sorted({path for name in _BUILD_FILES for path in _owned_named_files(root, name)})
    source_files = sorted(
        {path for pattern in _CPP_PATTERNS for path in _owned_pattern_files(root, pattern)}
    )
    workspaces = _workspace_manifests(manifests)

    preset_workspaces: dict[str, set[str]] = {}
    commands_before = len(payload["recommended_proof_commands"])
    for workspace, files in sorted(workspaces.items()):
        for path in files:
            if Path(path).name != "CMakePresets.json":
                continue
            commands = _extend_cmake_presets(
                payload,
                root=root,
                path=path,
                workspace=workspace,
            )
            for command in commands:
                match = _PRESET_RE.search(command)
                if match is not None:
                    preset_workspaces.setdefault(match.group("name"), set()).add(workspace)

    command_evidence = _extend_literal_commands(
        payload,
        root=root,
        workspaces=workspaces,
        preset_workspaces=preset_workspaces,
    )
    evidence = sorted(set(manifests + source_files + list(command_evidence)))
    if not evidence:
        return

    _base._merge_named_list(
        payload["detected_languages"],
        "cpp",
        list_field="evidence",
        values=evidence,
        confidence="high" if manifests else "medium",
    )

    cpp_commands = [
        item
        for item in payload["recommended_proof_commands"][commands_before:]
        if item.get("surface") == "cpp"
    ]
    command_workspaces = {
        str(item.get("source", {}).get("working_directory", "."))
        for item in cpp_commands
        if isinstance(item.get("source"), dict)
    }
    for workspace in sorted(workspaces):
        if workspace not in command_workspaces:
            payload["review_first_unknowns"].append(
                f"C++ workspace {workspace} detected but configure/build/test command is not proven"
            )
    if source_files and not manifests and not cpp_commands:
        payload["review_first_unknowns"].append(
            "C++ source files detected but build or test command is not proven"
        )
