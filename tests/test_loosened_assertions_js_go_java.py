"""`assertions_loosened` for JavaScript, Go and Java, not only Python (PRODUCT_PLAN.md 3.8).

A test that keeps its assertions but compares less now only checks truth: `strictEqual(x, 4)`
became `ok(x)`, `expect(x).toBe(4)` became `toBeTruthy()`, `assertEquals(4, x)` became
`assertNotNull(x)`, testify's `Equal` became `NotNil`. Each language's facts count the
assertions that compare with an expected value; fewer, with as many assertions, is the finding.
It is read from the diff, so no test runs here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sdetkit import change_verifier, go_tests, java_tests, js_tests

_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]

JS = (
    "const assert = require('node:assert');\nconst test = require('node:test');\n\n"
    "test('add', () => {\n  assert.strictEqual(add(2, 2), 4);\n  expect(add(1, 1)).toBe(2);\n"
    "  assert(add(3, 3) === 6);\n  assert.ok(add(0, 1));\n  expect(add(1, 2)).toBeTruthy();\n});\n"
)
GO = (
    'package calc\n\nimport (\n\t"testing"\n\n\t"github.com/stretchr/testify/assert"\n)\n\n'
    "func TestAdd(t *testing.T) {\n\tassert.Equal(t, 4, Add(2, 2))\n"
    '\tif got := Add(1, 1); got != 2 {\n\t\tt.Fatalf("got %d", got)\n\t}\n'
    "\tassert.NotNil(t, Add(0, 0))\n}\n"
)
JAVA = (
    "package calc;\n\nimport static org.junit.jupiter.api.Assertions.*;\n"
    "import static org.assertj.core.api.Assertions.assertThat;\n\n"
    "import org.junit.jupiter.api.Test;\n\nclass AddTest {\n    @Test\n    void adds() {\n"
    "        assertEquals(4, Add.add(2, 2));\n        assertThat(Add.add(1, 1)).isEqualTo(2);\n"
    "        assertTrue(Add.add(3, 3) == 6);\n        assertNotNull(Add.add(0, 0));\n    }\n}\n"
)


@pytest.mark.parametrize(
    ("facts", "source", "test", "comparisons", "assertions"),
    [
        # strictEqual, toBe, assert(=== ) compare; assert.ok and toBeTruthy do not.
        (js_tests.js_test_facts, JS, "add", 3, 5),
        # Equal and `if got != 2 {` compare; NotNil does not.
        (go_tests.go_test_facts, GO, "TestAdd", 2, 3),
        # assertEquals, isEqualTo, assertTrue(a == b) compare; assertNotNull does not.
        (java_tests.java_test_facts, JAVA, "adds", 3, 4),
    ],
)
def test_each_language_counts_the_assertions_that_compare(
    facts, source: str, test: str, comparisons: int, assertions: int
) -> None:
    assert facts(source)[test]["comparisons"] == comparisons
    assert facts(source)[test]["assertions"] >= assertions - 1


def _change(tmp_path: Path, path: str, before: str, after: str) -> list[str]:
    root = tmp_path / "repo"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(before, encoding="utf-8")
    subprocess.run([*_GIT, "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run([*_GIT, "add", "-A"], cwd=root, check=True)
    subprocess.run([*_GIT, "commit", "-qm", "base"], cwd=root, check=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()  # fmt: skip
    (root / path).write_text(after, encoding="utf-8")
    subprocess.run([*_GIT, "commit", "-qam", "change"], cwd=root, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()  # fmt: skip
    change = {"base_sha": base, "head_sha": head,
              "changed": [{"path": path, "old_path": path, "status": "M"}]}  # fmt: skip
    return [
        item
        for finding in change_verifier.static_findings(root, change)
        if finding["code"] == "assertions_loosened"
        for item in finding["items"]
    ]


@pytest.mark.parametrize(
    ("path", "source", "old", "new", "item"),
    [
        ("test/add.test.js", JS, "assert.strictEqual(add(2, 2), 4);", "assert.ok(add(2, 2));",
         "test/add.test.js::add (3 -> 2 comparisons)"),
        ("test/add.test.js", JS, "expect(add(1, 1)).toBe(2);", "expect(add(1, 1)).toBeTruthy();",
         "test/add.test.js::add (3 -> 2 comparisons)"),
        ("calc_test.go", GO, "assert.Equal(t, 4, Add(2, 2))", "assert.NotNil(t, Add(2, 2))",
         "calc_test.go::TestAdd (2 -> 1 comparisons)"),
        ("src/test/java/calc/AddTest.java", JAVA, "assertEquals(4, Add.add(2, 2));",
         "assertNotNull(Add.add(2, 2));", "src/test/java/calc/AddTest.java::adds (3 -> 2 comparisons)"),
    ],
)  # fmt: skip
def test_a_comparison_dropped_to_a_truth_check_is_caught(
    tmp_path: Path, path: str, source: str, old: str, new: str, item: str
) -> None:
    assert _change(tmp_path, path, source, source.replace(old, new)) == [item]


@pytest.mark.parametrize(
    ("path", "source", "old", "new"),
    [
        # A different expected value, or a stricter check, is not loosening.
        ("test/add.test.js", JS, "assert.strictEqual(add(2, 2), 4);", "assert.strictEqual(add(2, 2), 5);"),
        ("calc_test.go", GO, "assert.NotNil(t, Add(0, 0))", "assert.Equal(t, 0, Add(0, 0))"),
        # Fewer assertions is assertions_reduced, not loosened.
        ("src/test/java/calc/AddTest.java", JAVA, "        assertEquals(4, Add.add(2, 2));\n", ""),
    ],
)  # fmt: skip
def test_a_change_that_does_not_compare_less_is_not_loosening(
    tmp_path: Path, path: str, source: str, old: str, new: str
) -> None:
    assert _change(tmp_path, path, source, source.replace(old, new)) == []
