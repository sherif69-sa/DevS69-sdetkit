"""The install lane's npm half (PRODUCT_PLAN.md 2.2, 3.8).

`npm pack` makes the tarball `npm publish` would upload, `npm install` puts it in a new folder
with only its `dependencies`, and from there every entry point loads and every command runs
with `--help`. A file the checkout has and the package leaves out, a dependency the code loads
and `dependencies` leaves out, or a command that crashes is a blocker. A file that neither has
was never built here: `not_run`. The packages here have no dependencies, so npm needs no
registry: the cases run offline wherever node and npm are installed (GitHub's Ubuntu runners).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import install, install_npm

needs_npm = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("npm") is None,
    reason="needs node and npm (GitHub's Ubuntu runners have them)",
)

_SUM = "function sum(a, b) {\n  return a + b;\n}\n\nmodule.exports = { sum };\n"
_INDEX = "const { sum } = require('./lib/sum');\n\nmodule.exports = { add: sum };\n"
_CLI = (
    "#!/usr/bin/env node\n"
    "if (process.argv.includes('--help')) {\n  console.log('usage: tidy-sum A B');\n"
    "  process.exit(0);\n}\nconsole.log(require('../index').add(1, 2));\n"
)


@pytest.fixture(autouse=True)
def install_lane_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    # A cache of its own: a package npm cached elsewhere must not stand in for the registry.
    monkeypatch.setenv("NPM_CONFIG_CACHE", str(tmp_path / "npm-cache"))
    monkeypatch.setattr(lane, "LANES", {install.LANE_ID: install.LANE})


def _package(root: Path, manifest: dict[str, Any], files: dict[str, str]) -> Path:
    for name, text in {"package.json": json.dumps(manifest, indent=2) + "\n", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _manifest(**fields: Any) -> dict[str, Any]:
    return {"name": "tidy-sum", "version": "1.0.0", "main": "index.js", **fields}


def _record(root: Path) -> dict[str, Any]:
    result = lane.run_lanes(root)
    assert result.records, result.not_applicable
    record = dict(result.records[0])
    assert lane.validate_lane(record, project_root=root) == []
    return record


def _rules(record: dict[str, Any]) -> list[str]:
    return [finding["rule_id"] for finding in record["findings"]]


def _ran(record: dict[str, Any]) -> list[str]:
    return [Path(run["stdout"]).name.removesuffix(".stdout.txt") for run in record["tool_runs"]]


# --- a package that works ------------------------------------------------------------------------


@needs_npm
def test_a_package_that_packs_installs_and_loads_passes(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(
            files=["index.js", "index.d.ts", "lib/", "bin/"],
            bin={"tidy-sum": "bin/cli.js"},
            types="index.d.ts",
        ),  # fmt: skip
        {
            "index.js": _INDEX,
            "lib/sum.js": _SUM,
            "bin/cli.js": _CLI,
            "index.d.ts": "export declare function add(a: number, b: number): number;\n",
        },  # fmt: skip
    )

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])
    assert _ran(record) == [
        "npm-version",
        "npm-pack",
        "npm-install",
        "npm-load",
        "npm-bin-tidy-sum",
    ]
    # The tarball and the new folder are made outside the checkout.
    assert sorted(path.name for path in root.iterdir()) == [
        "bin", "index.d.ts", "index.js", "lib", "package.json"
    ]  # fmt: skip


@needs_npm
def test_an_es_module_package_loads_with_import(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        {
            "name": "tidy-esm",
            "version": "1.0.0",
            "type": "module",
            "exports": {".": {"import": "./index.js", "types": "./index.d.ts"}},
        },  # fmt: skip
        {"index.js": "export const answer = 42;\n"},
    )

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])


@needs_npm
def test_a_command_that_rejects_help_without_crashing_passes(tmp_path: Path) -> None:
    cli = "#!/usr/bin/env node\nconsole.error('unknown option --help');\nprocess.exit(2);\n"
    root = _package(
        tmp_path / "pkg",
        _manifest(bin={"tidy-sum": "cli.js"}),
        {"index.js": _SUM, "cli.js": cli},
    )

    assert _record(root)["status"] == "passed"


@needs_npm
def test_an_entry_point_that_throws_for_another_reason_is_not_a_packaging_fault(
    tmp_path: Path,
) -> None:
    # A browser library reaches for `window` as it loads: Node cannot run it, a bundler can.
    root = _package(tmp_path / "pkg", _manifest(), {"index.js": "window.tidy = 1;\n"})

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])


@needs_npm
def test_a_peer_dependency_the_users_project_provides_is_not_a_fault(tmp_path: Path) -> None:
    # zustand's entry point loads react, a peer the user's project brings. Optional here, so npm
    # does not fetch it: the new folder lacks it, as a project without react would.
    peers = {"peerDependencies": {"view-zz9": "*"},
             "peerDependenciesMeta": {"view-zz9": {"optional": True}}}  # fmt: skip
    cli = "#!/usr/bin/env node\nrequire('view-zz9');\n"
    root = _package(
        tmp_path / "pkg",
        _manifest(bin={"tidy-sum": "cli.js"}, **peers),
        {"index.js": "module.exports = require('view-zz9');\n", "cli.js": cli},
    )

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])


@needs_npm
def test_a_missing_module_that_is_not_a_peer_is_still_a_fault(tmp_path: Path) -> None:
    peers = {"peerDependencies": {"view-zz9": "*"},
             "peerDependenciesMeta": {"view-zz9": {"optional": True}}}  # fmt: skip
    root = _package(
        tmp_path / "pkg",
        _manifest(**peers),
        {"index.js": "require('view-zz9-other');\n"},
    )

    assert _rules(_record(root)) == ["install.import_fails"]


@needs_npm
def test_an_entry_point_that_exits_while_loading_is_still_read(tmp_path: Path) -> None:
    root = _package(tmp_path / "pkg", _manifest(), {"index.js": "process.exit(3);\n"})

    assert _record(root)["status"] == "passed"


# --- packages that break when installed ---------------------------------------------------------


@needs_npm
def test_a_file_the_package_leaves_out_fails_the_load(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg", _manifest(files=["index.js"]), {"index.js": _INDEX, "lib/sum.js": _SUM}
    )

    record = _record(root)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.import_fails"]
    [finding] = record["findings"]
    assert finding["severity"] == "blocker"
    assert "`require('tidy-sum')` fails after a fresh install" in finding["message"]
    assert "lib/sum.js, which the package leaves out" in finding["message"]
    assert "`files`" in finding["fix"]


@needs_npm
def test_an_es_module_file_the_package_leaves_out_fails_the_import(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        {
            "name": "tidy-esm",
            "version": "1.0.0",
            "type": "module",
            "files": ["index.js"],
            "exports": {".": {"import": "./index.js"}},
        },  # fmt: skip
        {
            "index.js": "export { sum } from './lib/sum.js';\n",
            "lib/sum.js": "export const sum = (a, b) => a + b;\n",
        },  # fmt: skip
    )

    record = _record(root)

    assert _rules(record) == ["install.import_fails"]
    assert "`import('tidy-esm')`" in record["findings"][0]["message"]
    assert "lib/sum.js" in record["findings"][0]["message"]


@needs_npm
def test_a_subpath_export_the_package_leaves_out_fails(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(files=["index.js"], exports={".": "./index.js", "./extra": "./extra.js"}),
        {"index.js": _SUM, "extra.js": _SUM},
    )

    record = _record(root)

    assert _rules(record) == ["install.import_fails"]
    assert "`require('tidy-sum/extra')`" in record["findings"][0]["message"]
    assert "extra.js" in record["findings"][0]["message"]


@needs_npm
def test_an_index_js_the_package_leaves_out_fails(tmp_path: Path) -> None:
    # No `main`: Node loads index.js, which `files` leaves out.
    manifest = {"name": "tidy-sum", "version": "1.0.0", "files": ["lib/"]}
    root = _package(tmp_path / "pkg", manifest, {"index.js": _INDEX, "lib/sum.js": _SUM})

    record = _record(root)

    assert _rules(record) == ["install.import_fails"]
    assert "index.js" in record["findings"][0]["message"]


@needs_npm
def test_a_dependency_only_in_dev_dependencies_fails_the_load(tmp_path: Path) -> None:
    # The checkout has it in node_modules (a dev dependency), so its own tests pass; a user
    # who installs the package does not get it.
    root = _package(
        tmp_path / "pkg",
        _manifest(devDependencies={"pad-left-zz9": "1.0.0"}),
        {
            "index.js": "const pad = require('pad-left-zz9');\n\nmodule.exports = pad;\n",
            "node_modules/pad-left-zz9/package.json": '{"name": "pad-left-zz9", "version": "1.0.0"}',
            "node_modules/pad-left-zz9/index.js": "module.exports = (s) => s;\n",
        },  # fmt: skip
    )

    record = _record(root)

    assert _rules(record) == ["install.import_fails"]
    [finding] = record["findings"]
    assert "it loads pad-left-zz9, which is not installed with it" in finding["message"]
    assert finding["fix"] == "Declare pad-left-zz9 in `dependencies` (not `devDependencies`)."


@needs_npm
def test_a_command_that_crashes_fails(tmp_path: Path) -> None:
    cli = "#!/usr/bin/env node\nthrow new TypeError('tidy-sum is broken');\n"
    root = _package(tmp_path / "pkg", _manifest(bin={"tidy-sum": "cli.js"}),
                    {"index.js": _SUM, "cli.js": cli})  # fmt: skip

    record = _record(root)

    assert _rules(record) == ["install.script_fails"]
    assert "TypeError: tidy-sum is broken" in record["findings"][0]["evidence"]


@needs_npm
def test_npm_packs_a_commands_file_whatever_files_says(tmp_path: Path) -> None:
    # npm always packs the files `bin` names (and `main`): `files` cannot leave them out.
    root = _package(
        tmp_path / "pkg",
        _manifest(files=["index.js"], bin={"tidy-sum": "bin/cli.js"}),
        {"index.js": _SUM, "bin/cli.js": _CLI},
    )

    assert _record(root)["status"] == "passed"


@needs_npm
def test_a_command_that_is_built_not_committed_is_not_run(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(bin={"tidy-sum": "dist/cli.js"}, scripts={"build": "tsc"}),
        {"index.js": _SUM, "src/cli.ts": "console.log('tidy');\n"},
    )

    record = _record(root)

    assert record["status"] == "not_run"
    assert "dist/cli.js" in record["not_run_reason"]


@needs_npm
def test_a_types_file_the_package_leaves_out_fails(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(files=["index.js"], types="index.d.ts"),
        {"index.js": _SUM, "index.d.ts": "export declare const sum: number;\n"},
    )

    record = _record(root)

    assert _rules(record) == ["install.types_missing"]


@needs_npm
def test_a_pack_script_that_fails_is_a_blocker(tmp_path: Path) -> None:
    root = _package(tmp_path / "pkg", _manifest(scripts={"prepack": "node -e process.exit(1)"}),
                    {"index.js": _SUM})  # fmt: skip

    record = _record(root)

    assert _rules(record) == ["install.install_fails"]
    assert "`npm pack` fails" in record["findings"][0]["message"]


# --- what it cannot judge -------------------------------------------------------------------------


@needs_npm
def test_an_entry_point_that_is_built_not_committed_is_not_run(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(main="dist/index.js", files=["dist/"], scripts={"build": "tsc"}),
        {"src/index.ts": "export const sum = 1;\n"},
    )

    record = _record(root)

    assert record["status"] == "not_run"
    assert "dist/index.js" in record["not_run_reason"]
    assert record["setup_command"] == "npm run build, then run the lane again."


@needs_npm
def test_a_registry_npm_cannot_reach_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Port 9 (discard) is closed: npm cannot fetch the dependency.
    monkeypatch.setenv("NPM_CONFIG_REGISTRY", "http://127.0.0.1:9/")
    monkeypatch.setenv("NPM_CONFIG_FETCH_RETRIES", "0")
    monkeypatch.setenv("NPM_CONFIG_FETCH_TIMEOUT", "3000")
    root = _package(tmp_path / "pkg", _manifest(dependencies={"left-pad": "1.3.0"}),
                    {"index.js": _SUM})  # fmt: skip

    record = _record(root)

    assert record["status"] == "not_run"
    assert "could not reach the registry" in record["not_run_reason"]


@pytest.mark.network
@needs_npm
def test_a_dependency_that_does_not_exist_is_a_blocker(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "pkg",
        _manifest(dependencies={"sdetkit-no-such-package-zz9": "1.0.0"}),
        {"index.js": _SUM},
    )

    record = _record(root)

    assert _rules(record) == ["install.install_fails"]


def test_without_npm_it_is_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane, "find_tool", lambda name: None)
    root = _package(tmp_path / "pkg", _manifest(), {"index.js": _SUM})

    record = _record(root)

    assert record["status"] == "not_run"
    assert record["not_run_reason"].startswith("npm is not installed")
    assert record["setup_command"] == install_npm.NODE_SETUP


def test_workspace_dependencies_are_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pnpm and yarn rewrite `workspace:` when they publish; `npm pack` keeps it as written.
    monkeypatch.setattr(lane, "find_tool", lambda name: name)
    root = _package(tmp_path / "pkg", _manifest(dependencies={"tidy-core": "workspace:*"}),
                    {"index.js": _SUM})  # fmt: skip

    record = _record(root)

    assert record["status"] == "not_run"
    assert "tidy-core@workspace:*" in record["not_run_reason"]


def test_a_pack_script_without_its_dev_dependencies_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane, "find_tool", lambda name: name)
    root = _package(
        tmp_path / "pkg",
        _manifest(scripts={"prepare": "tsc"}, devDependencies={"typescript": "5.9.3"}),
        {"index.js": _SUM},
    )

    record = _record(root)

    assert (record["status"], record["setup_command"]) == ("not_run", "npm ci")
    assert "`prepare`" in record["not_run_reason"]


def test_a_private_package_does_not_apply(tmp_path: Path) -> None:
    root = _package(tmp_path / "pkg", _manifest(private=True), {"index.js": _SUM})

    assert lane.run_lanes(root).not_applicable == ["install"]


# --- what it reads from package.json -------------------------------------------------------------


@pytest.mark.parametrize(
    ("manifest", "files", "entries"),
    [
        ({"main": "lib/main.js"}, {}, ["."]),
        ({}, {"index.js": ""}, ["."]),
        ({"bin": "cli.js"}, {}, []),
        ({"exports": "./index.js"}, {}, ["."]),
        ({"exports": {"import": "./index.mjs", "require": "./index.cjs"}}, {}, ["."]),
        (
            {
                "exports": {
                    ".": "./index.js",
                    "./extra": {"node": "./extra.js"},
                    "./types": {"types": "./types.d.ts"},
                    "./data/*": "./data/*.json",
                    "./package.json": "./package.json",
                    "./gone": None,
                }
            },  # fmt: skip
            {},
            [".", "./extra"],
        ),
        ({"exports": {".": {"types": "./index.d.ts"}}}, {}, []),
    ],
)
def test_the_entry_points_a_user_loads(
    tmp_path: Path, manifest: dict[str, Any], files: dict[str, str], entries: list[str]
) -> None:
    root = _package(tmp_path / "pkg", {"name": "tidy-sum", **manifest}, files)

    assert install_npm.entry_points(manifest, root, root) == entries


@pytest.mark.parametrize(
    ("bin", "commands"),
    [
        ("cli.js", {"tidy-sum": "cli.js"}),
        (
            {"tidy": "bin/tidy.js", "sum": "bin/sum.js"},
            {"tidy": "bin/tidy.js", "sum": "bin/sum.js"},
        ),
        (None, {}),
    ],
)
def test_the_commands_a_package_declares(bin: Any, commands: dict[str, str]) -> None:
    # A single `bin` path is a command named after the package, without its scope.
    assert install_npm.commands({"name": "@tidy/tidy-sum", "bin": bin}) == commands


def test_a_project_that_is_both_a_python_and_an_npm_package_gets_one_record(
    tmp_path: Path,
) -> None:
    evidence = tmp_path / "evidence"
    ctx = lane.LaneContext(root=tmp_path, evidence_dir=evidence)
    engine = {"name": "x", "version": None, "installed": True, "install_command": "x"}
    run = {"command": ["x"], "cwd": ".", "rc": 0, "duration": 0.1, "stdout": "o", "stderr": "e",
           "interpreter": None}  # fmt: skip
    passed = lane.build_lane(lane="install", status="passed", engine=engine,
                             evidence_dir=evidence, tool_runs=[run])  # fmt: skip
    skipped = lane.build_lane(lane="install", status="not_run", engine=engine,
                              evidence_dir=evidence, not_run_reason="npm is not installed.",
                              setup_command="Install Node.js")  # fmt: skip
    failed = lane.build_lane(
        lane="install", status="failed", engine=engine, evidence_dir=evidence, tool_runs=[run],
        findings=[lane.build_finding(severity="blocker", location={"command": "x"}, message="m",
                                     evidence="e", fix="f", verify="v",
                                     rule_id="install.import_fails")],
    )  # fmt: skip

    merged = install._merge(ctx, [("Python", passed), ("npm", skipped)])
    assert (merged["status"], merged["not_run_reason"], merged["setup_command"]) == (
        "not_run", "npm: npm is not installed.", "Install Node.js"
    )  # fmt: skip
    assert install._merge(ctx, [("Python", passed), ("npm", passed)])["status"] == "passed"
    worst = install._merge(ctx, [("Python", failed), ("npm", skipped)])
    assert worst["not_run_reason"] == "npm: npm is not installed."
    assert worst["setup_command"] == "Install Node.js"
    assert lane.lane_verdict(worst)["decision"] == "NO_SHIP"
    assert (worst["status"], [f["rule_id"] for f in worst["findings"]]) == (
        "failed", ["install.import_fails"]
    )  # fmt: skip


@needs_npm
def test_a_command_that_hangs_leaves_the_install_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = "#!/usr/bin/env node\nsetTimeout(() => {}, 30000);\n"
    root = _package(
        tmp_path / "pkg",
        _manifest(bin={"tidy-sum": "cli.js"}),
        {"index.js": _SUM, "cli.js": cli},
    )
    real_run = lane.run_tool

    def limit_help(command: list[str], **kwargs: Any) -> dict[str, Any]:
        if command[-1] == "--help":
            kwargs["timeout"] = 1
        return real_run(command, **kwargs)

    monkeypatch.setattr(lane, "run_tool", limit_help)
    record = _record(root)
    assert _ran(record)[-1] == "npm-bin-tidy-sum"
    assert record["tool_runs"][-1]["rc"] is None
    assert record["status"] == "not_run"
    assert "tidy-sum" in record["not_run_reason"] and "timed out" in record["not_run_reason"]
    assert "install" in record["setup_command"]
    assert lane.lane_verdict(record)["decision"] == "NOT_RUN"


@pytest.mark.parametrize("slow", ["npm-version", "npm-pack", "npm-install", "npm-load"])
def test_a_timed_out_npm_step_is_incomplete_even_when_it_left_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    root = _package(tmp_path / "pkg", _manifest(), {"index.js": _SUM})
    monkeypatch.setattr(lane, "find_tool", lambda name: name)

    def tool(command: list[str], *, cwd: Path, name: str, **kwargs: Any) -> dict[str, Any]:
        output = tmp_path / name
        output.write_text({"npm-version": "10.0.0", "npm-load": "[]"}.get(name, ""))
        if name == "npm-pack":
            (Path(command[-1]) / "tidy-sum.tgz").touch()
        if name == "npm-install":
            shutil.copytree(root, cwd / "node_modules" / "tidy-sum")
        return {
            "command": command,
            "rc": None if name == slow else 0,
            "stdout": str(output),
            "stderr": str(output),
            "duration": 1,
            "cwd": str(cwd),
            "interpreter": kwargs["interpreter"],
        }

    monkeypatch.setattr(lane, "run_tool", tool)
    record = _record(root)
    assert record["tool_runs"][-1]["rc"] is None
    assert record["status"] == "not_run"
    assert "time" in record["not_run_reason"]
    assert record["setup_command"] == install.VERIFY
    assert record["findings"] == []
