"""`coverage_threshold_lowered` for JavaScript and Java, not only Python's `fail_under`.

Jest's `coverageThreshold`, Vitest's `thresholds`, nyc's and c8's limits with `check-coverage`,
and JaCoCo's `<limit>` minimums: a change that lowers or removes one lets less-tested code pass,
so it is the blocking finding Python's `fail_under` already has. Read from the diff: no test runs.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from sdetkit import change_verifier, coverage_thresholds

_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]

PACKAGE = json.dumps({
    "name": "app", "scripts": {"test": "jest"},
    "jest": {"coverageThreshold": {"global": {"lines": 90, "branches": 80}}},
    "nyc": {"check-coverage": True, "lines": 85},
}, indent=2)  # fmt: skip
VITEST = (
    "import { defineConfig } from 'vitest/config';\n// lines: 1 in a comment is not a threshold\n"
    "export default defineConfig({\n  test: {\n    coverage: {\n"
    "      thresholds: { lines: 90, functions: 75 },\n    },\n  },\n});\n"
)
POM = """<project><build><plugins><plugin><artifactId>jacoco-maven-plugin</artifactId>
<executions><execution><id>check</id><goals><goal>check</goal></goals><configuration><rules><rule>
<element>BUNDLE</element><limits>
<limit><counter>LINE</counter><value>COVEREDRATIO</value><minimum>0.80</minimum></limit>
<limit><counter>BRANCH</counter><value>COVEREDRATIO</value><minimum>70%</minimum></limit>
</limits></rule></rules></configuration></execution></executions></plugin></plugins></build></project>
"""


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("package.json", PACKAGE, {"jest global lines": 90, "jest global branches": 80, "nyc lines": 85}),
        ("vitest.config.ts", VITEST, {"lines": 90, "functions": 75}),
        (".nycrc", json.dumps({"check-coverage": True, "branches": 60}), {"nyc branches": 60}),
        # Without check-coverage, nyc's numbers gate nothing.
        (".c8rc.json", json.dumps({"lines": 90}), {}),
        ("pom.xml", POM, {"jacoco LINE/COVEREDRATIO": 0.8, "jacoco BRANCH/COVEREDRATIO": 0.7}),
    ],
)  # fmt: skip
def test_each_format_gives_its_thresholds(name: str, text: str, expected: dict[str, float]) -> None:
    assert coverage_thresholds.thresholds(name, text) == expected


def _lowered(tmp_path: Path, path: str, before: str, after: str) -> list[str]:
    root = tmp_path / "repo"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(before, encoding="utf-8")
    subprocess.run([*_GIT, "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run([*_GIT, "add", "-A"], cwd=root, check=True)
    subprocess.run([*_GIT, "commit", "-qm", "base"], cwd=root, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    (root / path).write_text(after, encoding="utf-8")
    subprocess.run([*_GIT, "commit", "-qam", "change"], cwd=root, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    change = {
        "base_sha": base,
        "head_sha": head,
        "changed": [{"path": path, "old_path": path, "status": "M"}],
    }
    return [
        item
        for finding in change_verifier.static_findings(root, change)
        if finding["code"] == "coverage_threshold_lowered"
        for item in finding["items"]
    ]


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "item"),
    [
        ("package.json", PACKAGE, '"lines": 90', '"lines": 10', "package.json (jest global lines 90 -> 10)"),
        ("vitest.config.ts", VITEST, "lines: 90, ", "", "vitest.config.ts (lines 90 -> removed)"),
        ("pom.xml", POM, "<minimum>0.80</minimum>", "<minimum>0.10</minimum>",
         "pom.xml (jacoco LINE/COVEREDRATIO 0.8 -> 0.1)"),
    ],
)  # fmt: skip
def test_a_lowered_or_removed_threshold_is_caught(
    tmp_path: Path, path: str, before: str, old: str, new: str, item: str
) -> None:
    assert _lowered(tmp_path, path, before, before.replace(old, new)) == [item]


@pytest.mark.parametrize(
    ("path", "before", "old", "new"),
    [
        # Raised, and an unrelated edit.
        ("package.json", PACKAGE, '"lines": 90', '"lines": 95'),
        ("package.json", PACKAGE, '"scripts": {', '"private": true,\n  "scripts": {'),
        ("pom.xml", POM, "<minimum>70%</minimum>", "<minimum>75%</minimum>"),
    ],
)  # fmt: skip
def test_a_raised_threshold_or_another_edit_is_not_lowering(
    tmp_path: Path, path: str, before: str, old: str, new: str
) -> None:
    assert _lowered(tmp_path, path, before, before.replace(old, new)) == []
