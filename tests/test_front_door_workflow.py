"""The front door workflow: the required job on every change, the slow lanes where they can matter.

`sdetkit attack: slow lanes` runs attack's test_strength and flakiness lanes on sdetkit itself.
It takes about 46 minutes and no merge waits for it (plan item Q12), so it runs on a pull request
that changes a file those lanes load or install, or that carries the `slow-lanes` label, nightly
on main and by hand. The files are `SLOW_LANE_PATHS` in the decision step. The tests below
recompute them from the code: the modules the lanes and the commands they start import, as they
load, in a function or by name, so a module they come to load cannot fall outside the list.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "front-door.yml"
SRC = ROOT / "src"
# `python -m sdetkit <command>` runs sdetkit/__main__.py, which hands the command to sdetkit.cli.
# What a function imports counts, as in every module (a lazy import in `main` runs on every
# command), but in these, which only other commands run (cassette-get, investigate, doctor's
# report contract).
OTHER_COMMANDS = {
    "sdetkit.__main__": frozenset({"_cassette_get", "_investigate"}),
    "sdetkit.cli": frozenset({"_run_doctor_report_contract", "_run_cassette_get"}),
}


def _workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers() -> dict[str, Any]:
    workflow = _workflow()
    # PyYAML reads the `on` key as True.
    return workflow.get("on", workflow.get(True))


def _decide_step() -> dict[str, Any]:
    steps = _workflow()["jobs"]["slow-lanes-decision"]["steps"]
    return next(step for step in steps if step.get("id") == "decide")


def _listed() -> list[str]:
    return str(_decide_step()["env"]["SLOW_LANE_PATHS"]).split()


def _slow_lanes_script() -> str:
    steps = _workflow()["jobs"]["slow-lanes"]["steps"]
    return "\n".join(str(step.get("run", "")) for step in steps)


# The required job ---------------------------------------------------------------------------


def test_the_required_job_runs_on_every_event_and_is_never_skipped() -> None:
    attack = _workflow()["jobs"]["attack"]

    assert attack["name"] == "sdetkit attack"
    # A skipped job reads as passed, so a required job has no condition to skip on.
    assert "if" not in attack
    assert "needs" not in attack
    triggers = _triggers()
    assert triggers["push"] == {"branches": ["main"]}
    assert "workflow_dispatch" in triggers
    # Listing `labeled` replaces the default types: without synchronize, a push to a pull
    # request would not run the required job.
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "labeled",
    }


# The slow lanes: when they run --------------------------------------------------------------


def test_the_slow_lanes_run_only_when_the_decision_says_so() -> None:
    jobs = _workflow()["jobs"]
    slow, decision = jobs["slow-lanes"], jobs["slow-lanes-decision"]

    assert slow["name"] == "sdetkit attack: slow lanes"
    assert slow["needs"] == "slow-lanes-decision"
    # Only an explicit "false" skips them: a decision job that failed, and gave no answer,
    # reads as "run".
    assert slow["if"] == "${{ !cancelled() && needs.slow-lanes-decision.outputs.run != 'false' }}"
    assert decision["outputs"] == {"run": "${{ steps.decide.outputs.run }}"}
    assert decision["permissions"] == {"contents": "read"}
    checkout = decision["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    # The merge commit a pull request event checks out, and both its parents.
    assert checkout["with"]["fetch-depth"] == 2
    assert checkout["with"]["persist-credentials"] is False


def test_the_slow_lanes_run_nightly_and_no_run_of_another_event_cancels_them() -> None:
    assert [entry["cron"] for entry in _triggers()["schedule"]]
    # A newer run of the same pull request cancels the older one; the event is in the group, so
    # a push to main and the nightly run never cancel each other.
    assert _workflow()["concurrency"] == {
        "group": "front-door-${{ github.event_name }}-${{ github.ref }}",
        "cancel-in-progress": True,
    }


# The slow lanes: the files that start them, recomputed from the code ------------------------


def _module_file(name: str) -> Path | None:
    base = SRC.joinpath(*name.split("."))
    for candidate in (base / "__init__.py", base.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


def _path(name: str) -> str:
    found = _module_file(name)
    assert found is not None, name
    return found.relative_to(ROOT).as_posix()


def _source(name: str) -> str:
    return (ROOT / _path(name)).read_text(encoding="utf-8")


def _packages(name: str) -> list[str]:
    """The packages ``name`` is in: Python imports each of them before it."""

    parts = name.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts))]


def _type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _nodes(name: str) -> tuple[ast.AST, ...]:
    """The nodes of module ``name`` that can run on the way to the slow lanes: not the functions
    OTHER_COMMANDS names, and nothing under `if TYPE_CHECKING:` (its `else:` does)."""

    return _runnable(_source(name), OTHER_COMMANDS.get(name, frozenset()))


@cache
def _runnable(source: str, skip: frozenset[str]) -> tuple[ast.AST, ...]:
    def walk(tree: ast.AST) -> Iterator[ast.AST]:
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in skip:
                continue
            children: list[ast.AST] = [node]
            if isinstance(node, ast.If) and _type_checking(node.test):
                children = list(node.orelse)
            for child in children:
                yield child
                yield from walk(child)

    return tuple(walk(ast.parse(source)))


def _literal(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _python_resource(call: ast.Call) -> str | None:
    """The plugin source read via resources.files(package).joinpath(filename)."""

    match call.func:
        case ast.Attribute(
            value=ast.Call(
                func=ast.Attribute(value=ast.Name(id="resources"), attr="files"),
                args=[package],
            ),
            attr="joinpath",
        ) if len(call.args) == 1:
            name = _literal(package)
            filename = _literal(call.args[0]) or ""
            stem = filename.removesuffix(".py")
            if name and filename.endswith(".py") and stem.isidentifier():
                return f"{name}.{stem}"
    return None


def _imports(name: str) -> set[str]:
    """Find imports, literal dynamic module names and Python sources read as resources."""

    import sdetkit

    path = _path(name)
    package = name if path.endswith("/__init__.py") else name.rpartition(".")[0]
    found: set[str] = set()
    for node in _nodes(name):
        if isinstance(node, ast.Call) and node.args:
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in ("import_module", "__import__", "run_module"):
                found.add(_literal(node.args[0]) or "")
            elif called == "joinpath" and (resource := _python_resource(node)):
                found.add(resource)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                base = ".".join([*parts, node.module] if node.module else parts)
            else:
                base = node.module or ""
            found.add(base)
            for alias in node.names:
                # `from package import name` imports the submodule `name`; from sdetkit itself,
                # its `__getattr__` loads an alias or a subpackage's module of that name.
                found.add(f"{base}.{alias.name}")
                if base == "sdetkit":
                    found.add(sdetkit._ALIAS_MAP.get(alias.name, ""))
                    found.update(f"sdetkit.{sub}.{alias.name}" for sub in sdetkit._SUBPACKAGES)
    return {item for item in found if item.split(".")[0] == "sdetkit" and _module_file(item)}


def _run_by(tokens: Sequence[str | None]) -> list[str]:
    """The sdetkit modules each `-m sdetkit <command>` or `-m sdetkit.<module>` in ``tokens``
    runs, from the CLI's own tables (None: not a literal)."""

    from sdetkit.cli import COMMANDS, SUBCOMMANDS

    modules = []
    for at in range(len(tokens) - 1):
        target = tokens[at + 1] or ""
        if tokens[at] == "-m" and target.startswith("sdetkit."):
            # A package runs its __main__.py.
            modules += [name for name in (target, f"{target}.__main__") if _module_file(name)]
        elif tokens[at] == "-m" and target == "sdetkit":
            words: list[str] = []
            for token in tokens[at + 2 :]:
                if token is None or token.startswith("-"):
                    break
                words.append(token)
            if words and words[0] in SUBCOMMANDS:
                assert len(words) > 1, f"read the `{words[0]}` subcommand of {tokens} here"
                modules.append(SUBCOMMANDS[words[0]][words[1]][0])
            elif words and words[0] in COMMANDS:
                modules.append(COMMANDS[words[0]].module)
    return modules


def _started(name: str) -> list[str]:
    """The sdetkit modules that module ``name`` runs in a new process, from the commands it
    spells out (`[python, "-m", "sdetkit", "verify", "change", ...]`)."""

    return [
        started
        for node in _nodes(name)
        if isinstance(node, ast.List | ast.Tuple)
        for started in _run_by([_literal(item) for item in node.elts])
    ]


def _loaded(names: Iterable[str], idle: frozenset[str]) -> set[str]:
    """``names``, the packages they are in, and every sdetkit module they import or start in a
    new process; an ``idle`` module loads and does not run, so what it starts does not count."""

    seen: set[str] = set()
    todo = list(names)
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(_packages(name))
            todo.extend(_imports(name))
            todo.extend(() if name in idle else _started(name))
    return seen


@cache
def _needed() -> frozenset[str]:
    """Every file whose change can change what the slow-lanes job runs."""

    import sdetkit.front_door  # noqa: F401  (importing the package registers the lanes)
    from sdetkit import lanes

    script = _slow_lanes_script()
    # The command the job runs, the modules its inline Python imports, and the lanes it asks for.
    entry = _run_by(script.split())
    lane_ids = re.findall(r"--lane (\w+)", script)
    assert entry and lane_ids, "read the slow-lanes job's sdetkit command here"
    entry += re.findall(r"^\s*(?:from|import) (sdetkit[\w.]*)", script, flags=re.MULTILINE)
    for lane_id in lane_ids:
        entry.append(lanes.LANES[lane_id].run.__module__)
        assert _started(entry[-1]), f"read the sdetkit command {entry[-1]} runs here"
    # Importing sdetkit.front_door loads every lane, and the job runs two: what the others start
    # does not count. What every other module that loads starts does, and what that starts.
    idle = frozenset(
        lane.run.__module__ for lane_id, lane in lanes.LANES.items() if lane_id not in lane_ids
    )
    modules = _loaded([*OTHER_COMMANDS, *entry], idle)
    # What the job installs: the locked set, and the project (`pip install -e .` builds from
    # pyproject.toml, which also holds pytest's settings); and the workflow itself.
    locks = re.findall(r"--require-hashes -r (\S+)", script)
    assert locks, "the slow-lanes job installs from no locked set"
    installed = {"pyproject.toml", WORKFLOW.relative_to(ROOT).as_posix(), *locks}
    return frozenset({_path(name) for name in modules} | installed)


def _covers(entry: str, path: str) -> bool:
    return path == entry or (entry.endswith("/") and path.startswith(entry))


def _whole_package(directory: PurePosixPath, needed: frozenset[str]) -> bool:
    """Every module of the package is needed (its `__main__.py`, which no import loads, aside)."""

    folder = ROOT / directory
    if not (folder / "__init__.py").is_file():
        return False
    modules = [path for path in folder.rglob("*.py") if path.name != "__main__.py"]
    return all(path.relative_to(ROOT).as_posix() in needed for path in modules)


def _as_listed(needed: frozenset[str]) -> list[str]:
    """``needed`` as the list spells it: a package the lanes load whole, as its directory."""

    entries = set()
    for path in needed:
        entry = path
        for directory in PurePosixPath(path).parents:
            if _whole_package(directory, needed):
                entry = f"{directory}/"
        entries.add(entry)
    return sorted(entries)


def test_every_file_the_slow_lanes_load_or_install_starts_them() -> None:
    listed = _listed()
    missing = sorted(path for path in _needed() if not any(_covers(e, path) for e in listed))

    assert not missing, (
        "A pull request that changes these files would skip `sdetkit attack: slow lanes`, though "
        f"they change what it runs: {', '.join(missing)}. SLOW_LANE_PATHS in front-door.yml, "
        "recomputed from the code:\n" + "\n".join(_as_listed(_needed()))
    )


def test_the_list_names_nothing_the_slow_lanes_do_not_load_or_install() -> None:
    needed = _needed()
    extra = [
        entry
        for entry in _listed()
        if not (
            _whole_package(PurePosixPath(entry), needed) if entry.endswith("/") else entry in needed
        )
    ]

    assert not extra, (
        f"SLOW_LANE_PATHS starts the slow lanes on files they do not load or install: {extra}. "
        "A directory stands for a package they load whole. The list, recomputed from the code:\n"
        + "\n".join(_as_listed(needed))
    )


def test_the_list_is_spelled_as_the_code_gives_it() -> None:
    # One entry per line, sorted, so the list reads and diffs the same as the failure messages.
    assert _listed() == _as_listed(_needed())


def _needed_with(monkeypatch: pytest.MonkeyPatch, module: str, code: str) -> frozenset[str]:
    """What the slow lanes load or install once ``module`` also holds ``code``."""

    real = _source
    monkeypatch.setitem(
        globals(), "_source", lambda name: real(name) + ("\n" + code if name == module else "")
    )
    return _needed.__wrapped__()


@pytest.mark.parametrize(
    ("module", "code", "loaded"),
    [
        pytest.param(
            "sdetkit.cli",
            "def _stamp():\n    from .. import atomicio\n",
            "src/sdetkit/atomicio.py",
            id="a-lazy-import-on-the-way-to-every-command",
        ),
        pytest.param(
            "sdetkit.change_verifier",
            "def _gate(python):\n    return [python, '-m', 'sdetkit', 'gate', 'fast']\n",
            "src/sdetkit/gates/gate.py",
            id="a-command-a-module-they-load-starts",
        ),
        pytest.param(
            "sdetkit.flake_hunter.hunt",
            "def _mutate(python):\n    return (python, '-m', 'sdetkit.mutation_cli', 'run')\n",
            "src/sdetkit/mutation_cli.py",
            id="a-module-run-by-its-name",
        ),
        pytest.param(
            "sdetkit.changed_mutation",
            "import importlib\nATOMIC = importlib.import_module('sdetkit.atomicio')\n",
            "src/sdetkit/atomicio.py",
            id="importlib",
        ),
        pytest.param(
            "sdetkit.changed_mutation",
            "from importlib import resources\n"
            "SOURCE = resources.files('sdetkit').joinpath('atomicio.py').read_text()\n",
            "src/sdetkit/atomicio.py",
            id="python-resource",
        ),
    ],
)
def test_a_file_counts_however_the_slow_lanes_come_to_load_it(
    monkeypatch: pytest.MonkeyPatch, module: str, code: str, loaded: str
) -> None:
    assert loaded not in _needed()
    assert loaded in _needed_with(monkeypatch, module, code)


@pytest.mark.parametrize(
    ("module", "code"),
    [
        # Only `cassette-get` runs this function.
        pytest.param(
            "sdetkit.cli",
            "def _run_cassette_get(args):\n    from .. import atomicio\n",
            id="a-function-only-another-command-runs",
        ),
        # Importing sdetkit.front_door loads every lane; the job runs two of them.
        pytest.param(
            "sdetkit.front_door.code_security",
            "def _gate(python):\n    return [python, '-m', 'sdetkit', 'gate', 'fast']\n",
            id="a-command-a-lane-they-do-not-run-starts",
        ),
        pytest.param(
            "sdetkit.changed_mutation",
            "from importlib import resources\n"
            "DATA = resources.files('sdetkit').joinpath('atomicio.txt').read_text()\n",
            id="non-python-resource",
        ),
    ],
)
def test_what_loads_with_the_slow_lanes_but_never_runs_does_not_count(
    monkeypatch: pytest.MonkeyPatch, module: str, code: str
) -> None:
    assert _needed_with(monkeypatch, module, code) == _needed()


def test_the_order_plugin_loaded_as_a_resource_counts() -> None:
    assert "src/sdetkit/flake_hunter/order_plugin.py" in _needed()


# The decision step, run the way GitHub runs it ----------------------------------------------

needs_posix_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="runs the step with a POSIX bash"
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        + ["-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write(repo: Path, path: str, text: str = "x = 1\n") -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text, encoding="utf-8")


def _pull_request(folder: Path, change: Callable[[Path], object]) -> tuple[Path, str]:
    """A checkout as a pull request event makes it: HEAD merges the pull request into main.

    Returns the checkout and the pull request's head commit."""

    repo = folder / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    for path in (
        "README.md",
        "pyproject.toml",
        ".github/workflows/front-door.yml",
        "src/sdetkit/doctor.py",
        "src/sdetkit/front_door/strength.py",
    ):
        _write(repo, path)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "main")
    _git(repo, "switch", "-q", "-c", "topic")
    change(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "the change")
    head = _git(repo, "rev-parse", "HEAD")
    # Main moves on meanwhile; the merge commit's first parent is main, its second the head.
    _git(repo, "switch", "-q", "main")
    _write(repo, "CHANGELOG.md")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "main moves on")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "topic")
    return repo, head


def _decide(
    folder: Path, *, event: str = "pull_request", labeled: bool = False, head: str = ""
) -> tuple[str, str]:
    """Run the decision step in ``folder``: (what it wrote to GITHUB_OUTPUT, its summary)."""

    step = _decide_step()
    script = folder.parent / "decide.sh"
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    output, summary = folder.parent / "output", folder.parent / "summary"
    output.unlink(missing_ok=True)
    summary.unlink(missing_ok=True)
    env = {
        **os.environ,
        "EVENT": event,
        "LABELED": "true" if labeled else "false",
        "HEAD_SHA": head,
        "SLOW_LANE_PATHS": step["env"]["SLOW_LANE_PATHS"],
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    # GitHub runs a `run:` step with `bash -e`.
    done = subprocess.run(
        ["bash", "-e", str(script)], cwd=folder, env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    return output.read_text(encoding="utf-8"), summary.read_text(encoding="utf-8")


@needs_posix_bash
def test_a_pull_request_that_changes_no_file_they_run_skips_the_slow_lanes(
    tmp_path: Path,
) -> None:
    def change(repo: Path) -> None:
        _write(repo, "README.md", "more\n")
        _write(repo, "src/sdetkit/doctor.py", "x = 2\n")

    repo, head = _pull_request(tmp_path, change)
    output, summary = _decide(repo, head=head)

    assert output == "run=false\n"
    assert "skipped" in summary
    assert "slow-lanes label" in summary


LANE = "src/sdetkit/front_door/strength.py"


@needs_posix_bash
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda repo: _write(repo, LANE, "y = 2\n"), id="edit"),
        pytest.param(lambda repo: _write(repo, "src/sdetkit/front_door/new.py"), id="add"),
        pytest.param(
            lambda repo: _write(repo, "src/sdetkit/flake_hunter/order_plugin.py"),
            id="order-plugin",
        ),
        pytest.param(lambda repo: (repo / LANE).unlink(), id="delete"),
        pytest.param(lambda repo: _git(repo, "mv", LANE, "src/moved.py"), id="rename-out"),
        pytest.param(lambda repo: _write(repo, "pyproject.toml", "[project]\n"), id="pyproject"),
        pytest.param(
            lambda repo: _write(repo, ".github/workflows/front-door.yml", "on: push\n"),
            id="workflow",
        ),
    ],
)
def test_a_pull_request_that_changes_what_they_run_runs_the_slow_lanes(
    tmp_path: Path, change: Callable[[Path], object]
) -> None:
    repo, head = _pull_request(tmp_path, change)
    output, summary = _decide(repo, head=head)

    assert output == "run=true\n"
    assert "changes a file the slow lanes run" in summary


@needs_posix_bash
def test_the_slow_lanes_label_runs_them_on_any_pull_request(tmp_path: Path) -> None:
    repo, head = _pull_request(tmp_path, lambda repo: _write(repo, "README.md", "more\n"))
    output, summary = _decide(repo, head=head, labeled=True)

    assert output == "run=true\n"
    assert "slow-lanes label" in summary


@needs_posix_bash
def test_a_pull_request_of_more_than_100_files_is_read_whole(tmp_path: Path) -> None:
    # The GitHub API lists a pull request's files 100 to a page; git diff reads them all.
    def many(repo: Path, *, lane_file: bool) -> None:
        for number in range(150):
            _write(repo, f"docs/page{number:03}.md", "text\n")
        if lane_file:
            _write(repo, "src/sdetkit/front_door/zz_last.py")

    repo, head = _pull_request(tmp_path / "a", lambda repo: many(repo, lane_file=True))
    assert _decide(repo, head=head)[0] == "run=true\n"
    repo, head = _pull_request(tmp_path / "b", lambda repo: many(repo, lane_file=False))
    assert _decide(repo, head=head)[0] == "run=false\n"


@needs_posix_bash
def test_a_change_the_step_cannot_read_runs_the_slow_lanes(tmp_path: Path) -> None:
    repo, head = _pull_request(tmp_path / "a", lambda repo: _write(repo, "README.md", "more\n"))

    # HEAD is not the pull request's head merged into main.
    output, summary = _decide(repo, head="0" * 40)
    assert output == "run=true\n"
    assert "could not be read" in summary
    # HEAD is no merge commit at all.
    _git(repo, "checkout", "-q", head)
    assert _decide(repo, head=head)[0] == "run=true\n"
    # Not a git checkout.
    plain = tmp_path / "b" / "plain"
    plain.mkdir(parents=True)
    assert _decide(plain, head=head)[0] == "run=true\n"


@needs_posix_bash
def test_the_nightly_run_and_a_run_by_hand_run_them_and_a_push_to_main_does_not(
    tmp_path: Path,
) -> None:
    repo, _ = _pull_request(tmp_path, lambda repo: _write(repo, "README.md", "more\n"))

    assert _decide(repo, event="schedule")[0] == "run=true\n"
    assert _decide(repo, event="workflow_dispatch")[0] == "run=true\n"
    output, summary = _decide(repo, event="push")
    assert output == "run=false\n"
    assert "nightly" in summary
