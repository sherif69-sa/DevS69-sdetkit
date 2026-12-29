"""The install lane's npm half (plan 2.2, 3.8): does the package work when someone installs it?

The checkout hides a broken package: its tests load the source files from the tree, with every
dev dependency in node_modules. This half packs the package with `npm pack`, which runs its own
`prepack` and `prepare` scripts and keeps only what `npm publish` would upload (its `files`,
`.npmignore` and npm's own rules). It installs the tarball into a new, empty folder with
`npm install`, which brings the package's `dependencies` and none of its dev dependencies, as a
user gets it. From that folder it:

- loads every entry point the package declares: `main` (or `index.js`), and each path in
  `exports` with a target that runs. It loads them with `require()`, or `import()` for an ES
  module;
- runs every command in `bin` with `--help`;
- looks for the file `types` names.

A module the package cannot find is a blocker in two cases. One is a dependency the code loads
that is not installed with it (`dependencies` leaves it out). The other is a file the checkout
has and the package leaves out. A file that neither has was never built here, such as an entry
point under `dist/` that a build script makes. Then the half reads `not_run` and says to build
first, rather than blame the package. A command that crashes on `--help` is a blocker.

An entry point that loads but throws for another reason, such as a browser library reaching
for `window`, is not a packaging fault, and the half does not report it. Neither is a module
the package declares in `peerDependencies` or `optionalDependencies` that the new folder lacks:
the user's project provides a peer (zustand's entry point loads `react`), and an optional
dependency may not install on every platform. When npm cannot reach
the registry, the half is `not_run` with the reason, never a pass.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .. import lanes
from . import common

LANE_ID = "install"
VERIFY = "python -m sdetkit attack --lane install"
ENGINE = "npm pack, then npm install of the tarball into a new folder"
INSTALL_TIMEOUT = 900
RUN_TIMEOUT = 120
NODE_SETUP = "Install Node.js, which brings npm: https://nodejs.org"
# The oldest npm with `npm pack --pack-destination`: an older one would write the tarball into
# the checkout.
NPM_MIN = (7, 18)
_ENV = {
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    "NPM_CONFIG_FUND": "false",
    "NPM_CONFIG_AUDIT": "false",
}
# npm's error codes for a registry it could not reach, and for one that refused it.
_OFFLINE_CODES = frozenset(
    {
        "ENOTFOUND",
        "EAI_AGAIN",
        "ECONNREFUSED",
        "ECONNRESET",
        "ETIMEDOUT",
        "ENETUNREACH",
        "EHOSTUNREACH",
        "ERR_SOCKET_TIMEOUT",
    }
)
_REFUSED_CODES = frozenset({"E401", "E403", "EAUTHUNKNOWN", "EAUTHIP", "ENEEDAUTH"})
_NPM_CODE = re.compile(r"\bcode (E[A-Z0-9_]+)\b")
# Dependency specs that pnpm and yarn rewrite when they publish; `npm pack` keeps them as written.
_REWRITTEN = ("workspace:", "catalog:")
_PACK_SCRIPTS = ("prepack", "prepare", "postpack")
_TYPES_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")
# An uncaught exception: an error line and the stack under it.
_NODE_ERROR = re.compile(r"^\w*Error(?: \[[A-Z0-9_]+\])?: ", re.M)
_NODE_STACK = re.compile(r"^\s+at \S", re.M)
_MISSING_CODES = frozenset({"MODULE_NOT_FOUND", "ERR_MODULE_NOT_FOUND"})
_CANNOT_FIND = re.compile(r"Cannot find (?:module|package) '([^']+)'")
# Run with node in the new folder: load each entry point, report what failed and what is missing.
_LOADER = r"""
const path = require('node:path');
const { fileURLToPath } = require('node:url');
const [name, entries] = process.argv.slice(1);
// An entry point that ends the process (a command run on load) or fails later, outside the
// load, must not end this report.
const exit = process.exit.bind(process);
process.exit = (code) => {
  throw Object.assign(new Error(`process.exit(${code}) while loading`), { code: 'SDETKIT_EXIT' });
};
process.on('uncaughtException', () => {});
process.on('unhandledRejection', () => {});
const missingOf = (error) => {
  const found = /Cannot find (?:module|package) '([^']+)'/.exec(String((error && error.message) || ''));
  if (!found) return null;
  let target = found[1];
  if (target.startsWith('file:')) target = fileURLToPath(target);
  if (target.startsWith('.')) {
    const from = ((error && error.requireStack) || [])[0];
    if (from && path.isAbsolute(from)) target = path.resolve(path.dirname(from), target);
  }
  return path.isAbsolute(target) ? { file: target } : { package: target };
};
(async () => {
  const out = [];
  for (const entry of JSON.parse(entries)) {
    const spec = entry === '.' ? name : name + entry.slice(1);
    let error = null;
    try {
      require(spec);
    } catch (first) {
      const code = first && first.code;
      if (['ERR_REQUIRE_ESM', 'ERR_PACKAGE_PATH_NOT_EXPORTED', 'ERR_REQUIRE_ASYNC_MODULE'].includes(code)) {
        try { await import(spec); } catch (second) { error = second; }
      } else {
        error = first;
      }
    }
    out.push({
      entry,
      spec,
      code: error ? String((error && (error.code || error.name)) || 'Error') : null,
      message: error ? String((error && error.message) || error).split('\n')[0] : '',
      missing: error ? missingOf(error) : null,
    });
  }
  process.stdout.write(JSON.stringify(out) + '\n', () => exit(0));
})();
"""


def package(root: Path) -> dict[str, Any] | None:
    """The package.json of a package someone installs from npm (named, not private), or None."""

    try:
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("private"):
        return None
    name = data.get("name")
    return data if isinstance(name, str) and name.strip() else None


def _runs_code(target: Any) -> bool:
    """Whether an `exports` target resolves to code at run time: not types alone, not null."""

    if isinstance(target, str):
        return not target.endswith(_TYPES_SUFFIXES)
    if isinstance(target, list):
        return any(_runs_code(item) for item in target)
    if isinstance(target, dict):
        return any(_runs_code(v) for k, v in target.items() if k not in ("types", "typings"))
    return False


def entry_points(manifest: Mapping[str, Any], package_dir: Path, root: Path) -> list[str]:
    """The paths a user loads the package by: "." for the package itself, "./x" for a subpath.

    With `exports`, its paths whose target runs (no `*` patterns, not `./package.json`).
    Without, "." when there is a `main` or an `index.js` (in the package, or in the checkout
    at `root` when the package leaves it out); a package with neither (a command only) has
    none."""

    exports = manifest.get("exports")
    if exports is not None:
        if isinstance(exports, dict) and any(str(key).startswith(".") for key in exports):
            return sorted(
                key
                for key, target in exports.items()
                if isinstance(key, str)
                and key.startswith(".")
                and "*" not in key
                and key != "./package.json"
                and _runs_code(target)
            )
        return ["."] if _runs_code(exports) else []
    if manifest.get("main") or any((d / "index.js").is_file() for d in (package_dir, root)):
        return ["."]
    return []


def in_checkout(root: Path, rel: str) -> str | None:
    """The checkout's file a path names, the way Node resolves it (as written, with `.js`,
    `.json` or `.node` added, or as a folder's `index.js`), or None when it has none."""

    rel = rel.rstrip("/")
    candidates = (rel, f"{rel}.js", f"{rel}.json", f"{rel}.node", f"{rel}/index.js")
    return next((c for c in candidates if c and (root / c).is_file()), None)


def commands(manifest: Mapping[str, Any]) -> dict[str, str]:
    """The `bin` commands: {command: path in the package}."""

    name = str(manifest.get("name") or "")
    raw = manifest.get("bin")
    if isinstance(raw, str):
        return {name.rsplit("/", 1)[-1]: raw}
    if isinstance(raw, dict):
        return {str(key): str(value) for key, value in raw.items() if isinstance(value, str)}
    return {}


def _relative(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def _npm_code(output: str) -> str:
    match = _NPM_CODE.search(output)
    return match.group(1) if match else ""


def _offline(output: str) -> bool:
    return _npm_code(output) in _OFFLINE_CODES or bool(
        re.search(r"\bnpm (?:ERR!|error) network\b", output)
    )


def _tail(path: str, limit: int = 1500) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text.strip()[-limit:]


def _output(run: Mapping[str, Any]) -> str:
    return f"{_tail(str(run['stderr']), 4000)}\n{_tail(str(run['stdout']), 4000)}"


def _blocker(message: str, evidence: str, fix: str, rule: str) -> dict[str, Any]:
    return lanes.build_finding(
        severity="blocker",
        location={"command": VERIFY},
        message=message,
        evidence=evidence or message,
        fix=fix,
        verify=VERIFY,
        rule_id=f"{LANE_ID}.{rule}",
    )


def _version(text: str) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)", text)
    return (int(match.group(1)), int(match.group(2))) if match else ()


def run(ctx: lanes.LaneContext, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """The npm half of the install lane, on the package whose package.json is `manifest`."""

    engine = common.engine(ENGINE)
    npm, node = lanes.find_tool("npm"), lanes.find_tool("node")
    if npm is None or node is None:
        missing = "npm" if npm is None else "node"
        return common.not_run(
            LANE_ID, ctx, engine, f"{missing} is not installed: the npm package cannot be packed "
            "and installed.", setup=NODE_SETUP,
        )  # fmt: skip
    rewritten = sorted(
        f"{name}@{spec}"
        for group in ("dependencies", "peerDependencies", "optionalDependencies")
        if isinstance(manifest.get(group), dict)
        for name, spec in manifest[group].items()
        if isinstance(spec, str) and spec.startswith(_REWRITTEN)
    )
    if rewritten:
        return common.not_run(
            LANE_ID, ctx, engine,
            f"Its dependencies use specs that pnpm or yarn rewrites when it publishes "
            f"({', '.join(rewritten[:3])}); `npm pack` cannot pack them as published.",
            setup="Run the lane on the package as its package manager packs it.",
        )  # fmt: skip
    raw_scripts = manifest.get("scripts")
    scripts: Mapping[str, Any] = raw_scripts if isinstance(raw_scripts, dict) else {}
    builds = [name for name in _PACK_SCRIPTS if name in scripts]
    if builds and manifest.get("devDependencies") and not (ctx.root / "node_modules").is_dir():
        return common.not_run(
            LANE_ID, ctx, engine,
            f"`npm pack` runs its `{builds[0]}` script, which needs the dev dependencies, and "
            "node_modules is missing.",
            setup="npm ci",
        )  # fmt: skip
    work = Path(tempfile.mkdtemp(prefix="sdetkit-install-npm-"))
    try:
        return _check(ctx, engine, manifest, npm, node, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _check(
    ctx: lanes.LaneContext,
    engine: dict[str, Any],
    manifest: Mapping[str, Any],
    npm: str,
    node: str,
    work: Path,
) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []

    def tool(command: list[str], name: str, cwd: Path, timeout: int) -> dict[str, Any]:
        runs.append(lanes.run_tool(command, cwd=cwd, evidence_dir=ctx.evidence_dir, name=name,
                                   interpreter=node, timeout=timeout, env=_ENV))  # fmt: skip
        return runs[-1]

    version = tool([npm, "--version"], "npm-version", work, RUN_TIMEOUT)
    if version["rc"] is None:
        return common.not_run(
            LANE_ID, ctx, engine, "`npm --version` timed out.", setup=VERIFY, runs=runs
        )
    found = _version(_tail(str(version["stdout"])))
    if version["rc"] != 0 or found < NPM_MIN:
        return common.not_run(
            LANE_ID, ctx, engine,
            f"npm {'.'.join(map(str, NPM_MIN))} or later is needed to pack the package outside "
            "the checkout.",
            setup="npm install -g npm@latest", runs=runs,
        )  # fmt: skip
    packed = work / "pack"
    packed.mkdir()
    pack = tool([npm, "pack", "--pack-destination", str(packed)], "npm-pack", ctx.root,
                INSTALL_TIMEOUT)  # fmt: skip
    tarballs = sorted(packed.glob("*.tgz"))
    if pack["rc"] is None:
        return common.not_run(
            LANE_ID, ctx, engine, "`npm pack` timed out.", setup=VERIFY, runs=runs
        )
    if pack["rc"] != 0 or len(tarballs) != 1:
        output = _output(pack)
        if _offline(output):
            return common.not_run(LANE_ID, ctx, engine,
                                  "`npm pack` could not reach the registry for its scripts.",
                                  setup="Run it where npm can reach the registry.", runs=runs)  # fmt: skip
        return common.install_result(ctx, engine, runs, [_blocker(
            "`npm pack` fails: the package does not pack",
            output.strip()[-1500:],
            "Fix the package's `prepack` or `prepare` script, or its package.json, so "
            "`npm pack` makes a tarball: read npm's error.",
            "install_fails",
        )])  # fmt: skip
    consumer = work / "consumer"
    consumer.mkdir()
    (consumer / "package.json").write_text(
        json.dumps({"name": "sdetkit-install-check", "version": "1.0.0", "private": True}) + "\n",
        encoding="utf-8",
    )
    install = tool([npm, "install", "--no-audit", "--no-fund", str(tarballs[0])], "npm-install",
                   consumer, INSTALL_TIMEOUT)  # fmt: skip
    if install["rc"] is None:
        return common.not_run(
            LANE_ID, ctx, engine, "`npm install` timed out.", setup=VERIFY, runs=runs
        )
    if install["rc"] != 0:
        output = _output(install)
        if _offline(output):
            return common.not_run(LANE_ID, ctx, engine,
                                  "npm could not reach the registry to install the package.",
                                  setup="Run it where npm can reach the registry.", runs=runs)  # fmt: skip
        if _npm_code(output) in _REFUSED_CODES:
            return common.not_run(
                LANE_ID, ctx, engine,
                f"The registry refused npm ({_npm_code(output)}): a dependency needs a login.",
                setup="npm login, or set the registry token, then run it again.", runs=runs,
            )  # fmt: skip
        return common.install_result(ctx, engine, runs, [_blocker(
            "`npm install` of the packed package fails on a new folder",
            output.strip()[-1500:],
            "Declare dependencies that exist on the registry, and fix the package's install "
            "scripts: read npm's error.",
            "install_fails",
        )])  # fmt: skip
    name = str(manifest["name"])
    package_dir = consumer.joinpath("node_modules", *name.split("/"))
    try:
        installed = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return common.not_run(LANE_ID, ctx, engine,
                              f"npm installed the package but {name}'s package.json is unreadable.",
                              runs=runs)  # fmt: skip
    findings: list[dict[str, Any]] = []
    unbuilt: list[str] = []
    # What the user's project brings, or what may not install here: not the package's fault.
    provided = frozenset(
        str(dependency)
        for group in ("peerDependencies", "optionalDependencies")
        if isinstance(installed.get(group), dict)
        for dependency in installed[group]
    )

    def left_out(rel: str) -> str | None:
        """For a file the package needs and does not hold: the checkout's file when it has one
        (the package leaves it out); otherwise None, and the file is recorded as never built."""

        found = in_checkout(ctx.root, rel)
        if found is None:
            unbuilt.append(rel)
        return found

    incomplete: list[str] = []
    entries = entry_points(installed, package_dir, ctx.root)
    if entries:
        load = tool([node, "-e", _LOADER, name, json.dumps(entries)], "npm-load", consumer,
                    RUN_TIMEOUT)  # fmt: skip
        try:
            results = json.loads(Path(str(load["stdout"])).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            results = None
        if load["rc"] != 0 or not isinstance(results, list):
            return common.not_run(
                LANE_ID, ctx, engine,
                f"Loading {name}'s entry points did not finish"
                + (" in time." if load["rc"] is None else "; see the npm-load output."),
                setup=VERIFY, runs=runs,
            )  # fmt: skip
        for result in results:
            if not isinstance(result, dict) or result.get("code") not in _MISSING_CODES:
                continue  # loaded, or failed for a reason that is not the package's contents
            finding = _missing(result, name, package_dir, left_out, provided)
            if finding:
                findings.append(finding)
    for command, target in sorted(commands(installed).items()):
        rel = _relative(target)
        script = package_dir / rel
        if not script.is_file():
            if left_out(rel):
                findings.append(_blocker(
                    f"The `{command}` command's file, {rel}, is not in the package",
                    f"bin.{command} is {target}; the checkout has {rel}, the packed package does "
                    "not.",
                    "Add the file to `files` in package.json (or stop ignoring it in "
                    ".npmignore).",
                    "script_fails",
                ))  # fmt: skip
            continue
        if not _runs_with_node(script):
            continue
        ran = tool([node, str(script), "--help"], f"npm-bin-{_slug(command)}", consumer,
                   RUN_TIMEOUT)  # fmt: skip
        if ran["rc"] is None:
            incomplete.append(f"`{command} --help` timed out.")
            continue
        error = _tail(str(ran["stderr"]))
        cannot_find = _CANNOT_FIND.search(error)
        if cannot_find and _not_the_packages(cannot_find.group(1), provided):
            continue
        if ran["rc"] != 0 and _NODE_ERROR.search(error) and _NODE_STACK.search(error):
            findings.append(_blocker(
                f"The `{command}` command crashes after a fresh install of the package",
                error,
                "Make the command load with only what the package holds and declares: include "
                "its files and declare what it loads in `dependencies`.",
                "script_fails",
            ))  # fmt: skip
    for key in ("types", "typings"):
        declared = installed.get(key)
        if isinstance(declared, str) and declared:
            rel = _relative(declared)
            if not (package_dir / rel).is_file() and left_out(rel):
                findings.append(_blocker(
                    f"`{key}` names {rel}, which the package does not hold",
                    f"package.json {key} is {declared}; the checkout has {rel}, the packed "
                    "package does not.",
                    "Add the declaration file to `files` in package.json (or stop ignoring it "
                    "in .npmignore).",
                    "types_missing",
                ))  # fmt: skip
            break
    setup = VERIFY
    if unbuilt:
        build = "npm run build" if "build" in (installed.get("scripts") or {}) else ""
        incomplete.append(
            "The package needs files that are built, not committed, and neither the checkout "
            f"nor the package has them: {', '.join(sorted(set(unbuilt))[:5])}."
        )
        setup = f"{build or 'Build the package'}, then run the lane again."
    return common.install_result(ctx, engine, runs, findings, incomplete=incomplete, setup=setup)


def _package_name(specifier: str) -> str:
    """The package a bare specifier names: `lodash/fp` is lodash, `@a/b/c` is @a/b."""

    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


_LEAVES_OUT = "Add the file to `files` in package.json (or stop ignoring it in .npmignore)."


def _not_the_packages(specifier: str, provided: frozenset[str]) -> bool:
    """A missing module that is not the package's fault: a built-in of a newer Node
    (`node:sqlite`), or a peer or optional dependency it declares (`provided`)."""

    if specifier.startswith("node:"):
        return True
    bare = not specifier.startswith((".", "/")) and ":" not in specifier
    return bare and _package_name(specifier) in provided


def _missing(
    result: Mapping[str, Any],
    name: str,
    package_dir: Path,
    left_out: Callable[[str], str | None],
    provided: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """The finding for an entry point that failed because a module is missing, or None: a file
    never built here (`left_out` records it), a Node built-in this Node lacks, or a peer or
    optional dependency the package declares (`provided`)."""

    spec = str(result.get("spec") or name)
    loader = "import" if str(result.get("code")) == "ERR_MODULE_NOT_FOUND" else "require"
    failed = f"`{loader}('{spec}')` fails after a fresh install of the package"
    evidence = str(result.get("message") or "")
    missing = result.get("missing")
    if not isinstance(missing, dict) or not (missing.get("package") or missing.get("file")):
        return _blocker(f"{failed}: a module it loads is missing", evidence,
                        "Install the package into a new folder and read the error.",
                        "import_fails")  # fmt: skip
    other = str(missing.get("package") or "")
    if other and _not_the_packages(other, provided):
        return None
    if other and _package_name(other) != name:
        return _blocker(
            f"{failed}: it loads {other}, which is not installed with it",
            evidence,
            f"Declare {_package_name(other)} in `dependencies` (not `devDependencies`).",
            "import_fails",
        )
    if other:
        # The package itself, or a path in it by its own name (`name/lib/x`).
        rel = other[len(name) + 1 :] if other != name else _relative(_main(package_dir))
    else:
        file = Path(str(missing["file"])).resolve()
        try:
            rel = file.relative_to(package_dir.resolve()).as_posix()
        except ValueError:
            return _blocker(f"{failed}: {file.name}, in another installed package, is missing",
                            evidence, "Install the package into a new folder and read the error.",
                            "import_fails")  # fmt: skip
    found = left_out(rel)
    if found is None:
        return None
    return _blocker(
        f"{failed}: it loads {found}, which the package leaves out",
        f"{evidence} (the checkout has {found})",
        _LEAVES_OUT,
        "import_fails",
    )


def _main(package_dir: Path) -> str:
    try:
        data = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        data = {}
    main = data.get("main") if isinstance(data, dict) else None
    return str(main) if isinstance(main, str) and main else "index.js"


def _runs_with_node(script: Path) -> bool:
    """A JavaScript file, or a script whose `#!` line runs node: what `node <file>` can run."""

    if script.suffix in (".js", ".cjs", ".mjs"):
        return True
    try:
        with script.open("rb") as handle:
            first = handle.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"node" in first


def _slug(command: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", command) or "bin"
