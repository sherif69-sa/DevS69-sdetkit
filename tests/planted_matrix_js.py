"""The planted-defect matrix for JavaScript (PRODUCT_PLAN.md 3.8): the same 20 problems, planted
in a small npm project.

The clean base is an npm package with no dependencies, tested with Node's built-in runner
(`node --test`), so it runs without `npm ci` and without the network. Each defect mirrors the
Python matrix's entry of the same id. Where a lane does not read JavaScript yet, the entry is
`covered=False` with the reason, so "caught X of Y" stays honest and every gap is named.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.planted_matrix import _AWS_KEY, _RANDOM_KEY, Defect, _remove, _write

_NAME = "planted-js"
_PACKAGE = {
    "name": _NAME,
    "version": "1.0.0",
    "private": True,
    "scripts": {"test": "node --test"},
    # A coverage minimum (inert: nothing here runs c8), for the lowered-threshold defect.
    "c8": {"check-coverage": True, "lines": 90},
}
_SOURCE = "function add(a, b) {\n  return a + b;\n}\n\nmodule.exports = { add };\n"
_TEST = (
    "const assert = require('node:assert');\n"
    "const test = require('node:test');\n"
    "const { add } = require('../src/add');\n\n"
    "test('add', () => {\n  assert.strictEqual(add(2, 2), 4);\n});\n"
)
_CI = (
    "name: ci\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps:\n      - uses: actions/checkout@v4\n      - run: npm ci\n"
    "      - run: npx eslint .\n      - run: npm test\n      - run: npm audit\n"
)
_DISCOUNT = (
    "function add(a, b) {\n  return a + b;\n}\n\n"
    "function discount(price, percent) {\n  return price - price * percent / 100;\n}\n\n"
    "module.exports = { add, discount };\n"
)
_DISCOUNT_TEST = (
    "const assert = require('node:assert');\n"
    "const test = require('node:test');\n"
    "const { discount } = require('../src/add');\n\n"
    "test('no discount', () => {\n  assert.strictEqual(discount(100, 0), 100);\n});\n"
)
# The tests after the first need the state the first leaves: shuffled, most of them fail.
_ORDER_DEPENDENT_TEST = (
    "const assert = require('node:assert');\n"
    "const test = require('node:test');\n\n"
    "let ready = false;\n\n"
    "test('sets up', () => {\n  ready = true;\n});\n"
    + "".join(f"test('uses it {i}', () => {{\n  assert.ok(ready);\n}});\n" for i in range(5))
)
# Published (not private), its entry point src/add.js, and `files` naming that file alone.
_PUBLISHED = {
    **{key: value for key, value in _PACKAGE.items() if key != "private"},
    "main": "src/add.js",
    "files": ["src/add.js"],
}
_SUM = "function sum(a, b) {\n  return a + b;\n}\n\nmodule.exports = { sum };\n"
_ADD_WITH_SUM = (
    "const { sum } = require('./sum');\n\n"
    "function add(a, b) {\n  return sum(a, b);\n}\n\nmodule.exports = { add };\n"
)
_LOOK_ALIKE = "".join(("cross", "env"))
# child_process.exec runs its command through a shell.
_RUN = (
    "const { exec } = require('child_process');\n\n"
    "function run(command) {\n  exec(command);\n}\n\nmodule.exports = { run };\n"
)


def _lock(**packages: dict[str, str]) -> str:
    entries: dict[str, dict[str, str]] = {"": {"name": _NAME, "version": "1.0.0"}}
    entries.update({f"node_modules/{name}": info for name, info in packages.items()})
    lock = {"name": _NAME, "version": "1.0.0", "lockfileVersion": 3, "requires": True,
            "packages": entries}  # fmt: skip
    return json.dumps(lock, indent=2) + "\n"


def base(root: Path) -> None:
    files = {
        "package.json": json.dumps(_PACKAGE, indent=2) + "\n",
        "package-lock.json": _lock(),
        "src/add.js": _SOURCE,
        "test/add.test.js": _TEST,
        ".github/workflows/ci.yml": _CI,
        ".gitignore": "node_modules/\n.sdetkit/\nbuild/\ncoverage/\n",
    }
    files.update({name: f"# {name}\n" for name in
                  ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "LICENSE")})  # fmt: skip
    for name, text in files.items():
        _write(root, name, text)


_OFFLINE = (
    "the matrix runs offline, without `npm ci`, and a real {tool} comes from the dependencies"
)

DEFECTS: tuple[Defect, ...] = (
    Defect(
        "failing_test", "project checks", "project_checks",
        lambda r: _write(r, "test/add.test.js", _TEST.replace("), 4)", "), 5)")),
        rule_prefix="gate_fast.tests:javascript_typescript",
    ),
    Defect(
        "test_loading_error", "project checks", "project_checks",
        lambda r: _write(r, "test/add.test.js", _TEST.replace("'../src/add'", "'../src/missing'")),
        rule_prefix="gate_fast.tests:javascript_typescript",
    ),
    Defect("lint_error", "project checks", "project_checks", None, covered=False,
           why_not="gate fast runs the project's lint script; " + _OFFLINE.format(tool="eslint")),
    Defect("type_error", "project checks", "project_checks", None, covered=False,
           why_not="gate fast runs the project's typecheck script; " + _OFFLINE.format(tool="tsc")),
    Defect(
        "secret_in_a_file", "code security", "code_security",
        lambda r: _write(r, "src/config.js", f"module.exports = {{ key: '{_AWS_KEY}' }};\n"),
        rule_prefix="security.SEC_SECRET_PATTERN",
    ),
    Defect("credential_literal_in_source", "code security", "code_security", None,
           covered=False, why_not="the name-based credential guess reads Python, configuration and text files; in JavaScript source it finds a credential with a fixed shape only"),
    Defect(
        # node-config's settings file, with a random session secret.
        "secret_key_in_settings", "code security", "code_security",
        lambda r: _write(r, "config/default.json",
                         json.dumps({"session" + "Secret": _RANDOM_KEY}, indent=2) + "\n"),
        rule_prefix="security.SEC_SECRET_PATTERN",
    ),
    Defect(
        "dangerous_call", "code security", "code_security",
        lambda r: _write(r, "src/run.js", _RUN),
        rule_prefix="security.SEC_SUBPROCESS_SHELL_TRUE",
    ),
    Defect(
        # lodash 4.17.20: CVE-2021-23337, fixed in 4.17.21. Asks OSV, so it runs online.
        "vulnerable_pin", "dependencies", "code_security",
        lambda r: _write(r, "package-lock.json", _lock(lodash={"version": "4.17.20"})),
        rule_prefix="security.SEC_DEP_VULN", network=True,
    ),
    Defect(
        "look_alike_package", "dependencies", "dependencies",
        lambda r: _write(r, "package-lock.json", _lock(**{_LOOK_ALIKE: {"version": "1.0.0"}})),
        rule_prefix="provenance.SUSPICIOUS_NAME",
    ),
    Defect(
        # A range, and no lockfile to pin it: every install may get another version.
        "unpinned_requirement", "dependencies", "dependencies",
        lambda r: (_write(r, "package.json", json.dumps(
            {**_PACKAGE, "dependencies": {"left-pad": "^1.3.0"}}, indent=2) + "\n"),
            (r / "package-lock.json").unlink())[-1],
        caught_as=("review", "failed"), rule_prefix="provenance.UNPINNED",
    ),
    Defect(
        "disallowed_license", "dependencies", "dependencies",
        lambda r: _write(r, "package-lock.json",
                         _lock(readline={"version": "1.0.0", "license": "GPL-3.0"})),  # fmt: skip
        rule_prefix="provenance.LICENSE_RISK",
    ),
    Defect(
        "no_ci", "repository health", "repo_health", _remove(".github/workflows/ci.yml"),
        caught_as=("review",), rule_prefix="doctor.ci_workflows",
    ),
    Defect(
        # strictEqual(x, 4) became ok(x): one assertion still, no comparison.
        "weakened_assertion", "test integrity", "test_integrity",
        lambda r: _write(r, "test/add.test.js",
                         _TEST.replace("assert.strictEqual(add(2, 2), 4);", "assert.ok(add(2, 2));")),
        caught_as=("review", "failed"), rule_prefix="verify_change.assertions_loosened",
        uncommitted=True,
    ),
    Defect(
        "skipped_test", "test integrity", "test_integrity",
        lambda r: _write(r, "test/add.test.js", _TEST.replace("test('add', ()", "test.skip('add', ()")),
        caught_as=("review", "failed"), rule_prefix="verify_change.skip_added", uncommitted=True,
    ),
    Defect(
        # Not in the Python list: the JavaScript form of a weakened test that is caught.
        "deleted_assertion", "test integrity", "test_integrity",
        lambda r: _write(r, "test/add.test.js",
                         _TEST.replace("assert.strictEqual(add(2, 2), 4);", "add(2, 2);")),  # fmt: skip
        caught_as=("review", "failed"), rule_prefix="verify_change.assertions_", uncommitted=True,
    ),
    Defect(
        # c8's line minimum 90 became 10.
        "lowered_threshold", "test integrity", "test_integrity",
        lambda r: _write(r, "package.json", json.dumps(
            {**_PACKAGE, "c8": {"check-coverage": True, "lines": 10}}, indent=2) + "\n"),
        caught_as=("review", "failed"), rule_prefix="verify_change.coverage_threshold_lowered",
        uncommitted=True,
    ),
    Defect(
        "secret_in_git_history", "code security", "code_security",
        lambda r: _write(r, "src/settings.js", f"module.exports = {{ key: '{_AWS_KEY}' }};\n"),
        rule_prefix="security.SEC_SECRET_IN_HISTORY", in_history=True,
    ),
    Defect(
        # discount() is tested at 0% only: `-` to `+` still passes.
        "surviving_mutant", "test strength", "test_strength",
        lambda r: (_write(r, "src/add.js", _DISCOUNT),
                   _write(r, "test/discount.test.js", _DISCOUNT_TEST))[-1],  # fmt: skip
        caught_as=("review",), rule_prefix="test_strength.surviving_mutant", uncommitted=True,
    ),
    Defect(
        # node --test-random-seed (Node 26.1 and later) runs them in other orders.
        "order_dependent_test", "flakiness", "flakiness",
        lambda r: _write(r, "test/state.test.js", _ORDER_DEPENDENT_TEST),
        caught_as=("review",), rule_prefix="flakiness.flaky_test",
    ),
    Defect(
        # src/add.js loads src/sum.js, which `files` leaves out: the checkout's tests pass, the
        # package a user installs from npm cannot load.
        "broken_fresh_install", "install", "install",
        lambda r: (_write(r, "package.json", json.dumps(_PUBLISHED, indent=2) + "\n"),
                   _write(r, "src/sum.js", _SUM),
                   _write(r, "src/add.js", _ADD_WITH_SUM))[-1],
        rule_prefix="install.import_fails",
    ),
)  # fmt: skip

# Lanes that may report "not tested" on the clean JavaScript project, and nothing else. The
# flakiness lane passes it where node shuffles node --test (26.1 and later), each run a tool run;
# where node is older it cannot shuffle, and reads not tested.
NOT_RUN_YET: set[str] = set()
NOT_RUN_ON_OLD_NODE = {"flakiness"}
