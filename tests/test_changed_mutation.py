"""Changed-line mutation for `sdetkit verify change` (`--mutate`)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import change_verifier, changed_mutation, mcp_server
from sdetkit.changed_mutation import Mutant
from sdetkit.utils.patchio import decode_git_output

needs_coverage = pytest.mark.skipif(
    shutil.which("git") is None or importlib.util.find_spec("coverage") is None,
    reason="needs git and coverage",
)
needs_node = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("node") is None, reason="needs git and node"
)
needs_go = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("go") is None, reason="needs git and go"
)


def _afters(path: str, source: str, line: int) -> list[tuple[str, str]]:
    return [
        (mutant.kind, mutant.after.strip())
        for mutant in changed_mutation.line_mutants(path, source, [line]).get(line, [])
    ]


# --- what gets mutated ----------------------------------------------------------------------


def test_python_mutants_come_from_the_tokens_most_telling_first() -> None:
    source = (
        "def grade(score, *, strict=False):\n"
        "    if score >= 50 and not strict:  # pass mark: 50 < x\n"
        '        return "pass < fail"\n'
        "    return None\n"
        "    total = total + 1\n"
        "    ok = name not in seen and value is not None\n"
    )

    assert _afters("g.py", source, 2) == [
        ("comparison", "if score > 50 and not strict:  # pass mark: 50 < x"),
        ("logic", "if score >= 50 or not strict:  # pass mark: 50 < x"),
        ("negation", "if not (score >= 50 and not strict):  # pass mark: 50 < x"),
        ("negation", "if score >= 50 and strict:  # pass mark: 50 < x"),
        ("constant", "if score >= 51 and not strict:  # pass mark: 50 < x"),
    ]
    # Strings and comments are never edited; a returned value becomes None.
    assert _afters("g.py", source, 3) == [("return", "return None")]
    assert _afters("g.py", source, 4) == []
    assert _afters("g.py", source, 5) == [
        ("arithmetic", "total = total - 1"),
        ("constant", "total = total + 2"),
    ]
    # `not in` and `is not` are comparisons of their own; only `and` is mutated there.
    assert _afters("g.py", source, 6) == [("logic", "ok = name not in seen or value is not None")]
    # The `*` that marks keyword-only arguments is not an operator; a product is.
    assert _afters("g.py", source, 1) == [("boolean", "def grade(score, *, strict=True):")]
    assert _afters("p.py", "y = f(-x) * a / 2\n", 1) == [
        ("arithmetic", "y = f(+x) * a / 2"),
        ("arithmetic", "y = f(-x) / a / 2"),
        ("arithmetic", "y = f(-x) * a * 2"),
        ("constant", "y = f(-x) * a / 3"),
    ]


def test_calls_are_swapped_for_their_counterpart() -> None:
    assert _afters("v.py", 'head, _, tail = vpath.rpartition("/")\n', 1) == [
        ("counterpart", 'head, _, tail = vpath.partition("/")')
    ]
    assert _afters("v.py", 'a, b = p.rsplit("/", 1)\n', 1) == [
        ("counterpart", 'a, b = p.split("/", 1)'),
        ("constant", 'a, b = p.rsplit("/", 2)'),
    ]
    # Without a maximum, split and rsplit give the same parts: no mutant that cannot fail.
    assert _afters("v.py", 'parts = p.split("/")\n', 1) == []
    assert _afters("v.py", 'parts = p.split(sep=",",)\n', 1) == []
    assert _afters("v.py", "parts = p.split(f(a, b))\n", 1) == []
    assert _afters("v.py", "ok = name.startswith(x) and max(a, b) > 0\n", 1) == [
        ("comparison", "ok = name.startswith(x) and max(a, b) >= 0"),
        ("logic", "ok = name.startswith(x) or max(a, b) > 0"),
        ("counterpart", "ok = name.endswith(x) and max(a, b) > 0"),
        ("counterpart", "ok = name.startswith(x) and min(a, b) > 0"),
        ("constant", "ok = name.startswith(x) and max(a, b) > 1"),
    ]
    # A definition, an attribute that is not a call and a name of one's own are left alone.
    assert _afters("v.py", "def max(a):\n", 1) == []
    assert _afters("v.py", "limit = config.max\n", 1) == []
    assert _afters("v.py", "y = obj.any(x)\n", 1) == []

    assert _afters("f.js", 'if (s.startsWith("a")) n = Math.max(a, b);\n', 1) == [
        ("negation", 'if (!(s.startsWith("a"))) n = Math.max(a, b);'),
        ("counterpart", 'if (s.endsWith("a")) n = Math.max(a, b);'),
        ("counterpart", 'if (s.startsWith("a")) n = Math.min(a, b);'),
    ]
    assert _afters("p.go", '\tok := strings.HasPrefix(p, "/")\n', 1) == [
        ("counterpart", 'ok := strings.HasSuffix(p, "/")')
    ]
    # In a string the name is text, not a call.
    assert _afters("f.js", 'log(".startsWith(");\n', 1) == []


def test_conditions_with_no_operator_to_mutate_are_negated() -> None:
    assert _afters("p.py", "    if isinstance(value, (bytes, int)):\n", 1) == [
        ("negation", "if not (isinstance(value, (bytes, int))):")
    ]
    assert _afters(
        "p.py", "text = value.decode() if isinstance(value, bytes) else str(value)\n", 1
    ) == [("negation", "text = value.decode() if not (isinstance(value, bytes)) else str(value)")]
    assert _afters("p.py", "names = [n for n in items if n.ok]\n", 1) == [
        ("negation", "names = [n for n in items if not (n.ok)]")
    ]
    assert _afters("p.py", "    while queue:  # until empty\n", 1) == [
        ("negation", "while not (queue):  # until empty")
    ]
    assert _afters("p.py", "    elif items:\n", 1) == [("negation", "elif not (items):")]
    # A condition that is a negation already gets the dropped `not` only; one that goes on
    # to the next line is left alone.
    assert _afters("p.py", "    if not done:\n", 1) == [("negation", "if done:")]
    assert _afters("p.py", "    if (a\n        and b):\n        pass\n", 1) == []

    assert _afters("f.js", "  if (ready(x)) {\n", 1) == [("negation", "if (!(ready(x))) {")]
    assert _afters("C.java", "    while (it.hasNext()) {\n", 1) == [
        ("negation", "while (!(it.hasNext())) {")
    ]
    assert _afters("f.js", "  if (!ready) {\n", 1) == [("negation", "if (ready) {")]
    assert _afters("p.go", "\tif ok {\n", 1) == [("negation", "if !(ok) {")]
    # Go's `if v, err := f(); err != nil {` has an init statement: only its comparison.
    assert _afters("p.go", "\tif v, err := f(); err != nil {\n", 1) == [
        ("comparison", "if v, err := f(); err == nil {")
    ]


def test_go_java_and_javascript_mutants_skip_strings_comments_and_types() -> None:
    go = (
        "package calc\n\n"
        'import "fmt"\n\n'
        "func Ok(a, b int, ok bool) bool {\n"
        "\tif a < b && !ok { // a < b\n"
        '\t\tfmt.Println("a + b")\n'
        "\t}\n"
        "\treturn a*2 > b - 1\n"
        "}\n"
    )
    assert _afters("calc.go", go, 3) == []
    assert _afters("calc.go", go, 6) == [
        ("comparison", "if a <= b && !ok { // a < b"),
        ("logic", "if a < b || !ok { // a < b"),
        ("negation", "if !(a < b && !ok) { // a < b"),
        ("negation", "if a < b && ok { // a < b"),
    ]
    # A `+` on a line with a string is concatenation: not mutated in Go or Java.
    assert _afters("calc.go", go, 7) == []
    assert _afters("calc.go", go, 9) == [
        ("comparison", "return a*2 >= b - 1"),
        ("arithmetic", "return a*2 > b + 1"),
        ("constant", "return a*3 > b - 1"),
        ("constant", "return a*2 > b - 2"),
    ]

    java = (
        "import java.util.List;\n"
        "class C {\n"
        "    List<String> names = new ArrayList<>();\n"
        '    String s = "a" + count;\n'
        "    boolean big(int n) { return n >= 10 || flag == true; }\n"
        "}\n"
    )
    assert _afters("C.java", java, 1) == []
    assert _afters("C.java", java, 3) == []
    assert _afters("C.java", java, 4) == []
    assert _afters("C.java", java, 5) == [
        ("comparison", "boolean big(int n) { return n > 10 || flag == true; }"),
        ("comparison", "boolean big(int n) { return n >= 10 || flag != true; }"),
        ("logic", "boolean big(int n) { return n >= 10 && flag == true; }"),
        ("boolean", "boolean big(int n) { return n >= 10 || flag == false; }"),
        ("constant", "boolean big(int n) { return n >= 11 || flag == true; }"),
    ]

    js = "export function f(a, b) {\n  return a === b ? `${a + b}` : a + 1;\n}\nconst x = y - 1;\n"
    assert _afters("f.js", js, 2) == [
        ("comparison", "return a !== b ? `${a + b}` : a + 1;"),
        ("return", "return undefined;"),
        ("constant", "return a === b ? `${a + b}` : a + 2;"),
    ]
    assert _afters("f.js", js, 4) == [
        ("arithmetic", "const x = y + 1;"),
        ("constant", "const x = y - 2;"),
    ]
    # TypeScript can type-check a returned value or an operator: those are left alone.
    assert _afters("f.ts", js, 4) == [("constant", "const x = y - 2;")]
    assert changed_mutation.line_mutants("notes.md", "a < b\n", [1]) == {}


def test_c_and_cpp_mutants_skip_preprocessor_and_mutate_operators() -> None:
    for ext in (
        ".c",
        ".h",
        ".cpp",
        ".cc",
        ".cxx",
        ".hpp",
        ".hxx",
        ".hh",
        ".inl",
        ".ipp",
        ".tpp",
    ):
        assert changed_mutation.language(f"test{ext}") == "c"

    c_source = (
        "#include <stdio.h>\n"
        "#define MAX_RETRIES 3\n"
        "// line comment with a < b\n"
        "/* multi-line\n"
        "   comment */\n"
        "bool check(int score, bool strict) {\n"
        "    if (score >= 50 && !strict) {\n"
        '        printf("score >= 50\\n");\n'
        "        return score + 1;\n"
        "    }\n"
        "    int diff = score - 10;\n"
        "    return false;\n"
        "}\n"
    )
    # Preprocessor lines are skipped
    assert _afters("check.c", c_source, 1) == []
    assert _afters("check.h", c_source, 2) == []
    # Comments are skipped
    assert _afters("check.c", c_source, 3) == []
    # If condition with comparison, logic, condition negation, and boolean negation
    assert _afters("check.c", c_source, 7) == [
        ("comparison", "if (score > 50 && !strict) {"),
        ("logic", "if (score >= 50 || !strict) {"),
        ("negation", "if (!(score >= 50 && !strict)) {"),
        ("negation", "if (score >= 50 && strict) {"),
        ("constant", "if (score >= 51 && !strict) {"),
    ]
    # String content is untouched
    assert _afters("check.c", c_source, 8) == []
    # Arithmetic and constant
    assert _afters("check.c", c_source, 9) == [
        ("arithmetic", "return score - 1;"),
        ("constant", "return score + 2;"),
    ]
    assert _afters("check.c", c_source, 11) == [
        ("arithmetic", "int diff = score + 10;"),
        ("constant", "int diff = score - 11;"),
    ]
    # Boolean literal mutation
    assert _afters("check.c", c_source, 12) == [
        ("boolean", "return true;"),
    ]

    cpp_source = (
        "#include <vector>\n"
        "#include <algorithm>\n"
        "void process() {\n"
        "    std::vector<int> items;\n"
        "    int lo = std::min(a, b);\n"
        "    int first = vec.front();\n"
        "    int last = ptr->back();\n"
        "    while (it != items.end()) {\n"
        "        bool ok = true;\n"
        "    }\n"
        "}\n"
    )
    # Templates with no whitespace are not comparison operators
    assert _afters("proc.cpp", cpp_source, 4) == []
    # C++ scoped counterpart std::min -> std::max
    assert _afters("proc.cpp", cpp_source, 5) == [
        ("counterpart", "int lo = std::max(a, b);"),
    ]
    # C++ method counterpart .front() -> .back()
    assert _afters("proc.hpp", cpp_source, 6) == [
        ("counterpart", "int first = vec.back();"),
    ]
    # C++ arrow counterpart ->back() -> ->front()
    assert _afters("proc.cc", cpp_source, 7) == [
        ("counterpart", "int last = ptr->front();"),
    ]
    # while condition with != and .end() -> .begin()
    assert _afters("proc.cxx", cpp_source, 8) == [
        ("comparison", "while (it == items.end()) {"),
        ("negation", "while (!(it != items.end())) {"),
        ("counterpart", "while (it != items.begin()) {"),
    ]
    assert _afters("proc.cxx", cpp_source, 9) == [
        ("boolean", "bool ok = false;"),
    ]


def test_mutants_spread_over_the_lines_one_per_line_first() -> None:
    source = "".join(f"x{n} = {n} < y and z\n" for n in range(1, 7))
    candidates = {"m.py": changed_mutation.line_mutants("m.py", source, range(1, 7))}
    sources = {"m.py": source}

    three = changed_mutation.select_mutants(candidates, sources, 3)
    eight = changed_mutation.select_mutants(candidates, sources, 8)

    assert [(m.line, m.kind) for m in three] == [
        (1, "comparison"),
        (3, "comparison"),
        (5, "comparison"),
    ]
    assert [(m.line, m.kind) for m in eight] == [
        *((line, "comparison") for line in range(1, 7)),
        (1, "logic"),
        (2, "logic"),
    ]
    # A Python mutant that does not parse is skipped for the line's next one.
    bad = Mutant("m.py", 1, "comparison", "x1 = 1 < y and z", "x1 = 1 << < y and z")
    good = Mutant("m.py", 1, "logic", "x1 = 1 < y and z", "x1 = 1 < y or z")
    assert changed_mutation.select_mutants({"m.py": {1: [bad, good]}}, sources, 5) == [good]


def test_long_lines_are_shortened_in_the_report() -> None:
    fits = "x" * changed_mutation.LINE_CHARS
    longer = fits + "y"

    assert changed_mutation._short(f"    {fits}  ") == fits
    assert changed_mutation._short(longer) == fits[:-1] + "…"


def test_a_mutant_is_written_and_the_file_put_back(tmp_path: Path) -> None:
    file = tmp_path / "pkg" / "m.py"
    file.parent.mkdir()
    file.write_bytes(b"a = 1\r\nb = a < 2\r\n")
    compiled = file.parent / "__pycache__" / "m.cpython-311.pyc"
    compiled.parent.mkdir()
    compiled.write_bytes(b"stale")
    mutant = Mutant("pkg/m.py", 2, "comparison", "b = a < 2", "b = a <= 2")

    with changed_mutation.applied(tmp_path, mutant):
        assert file.read_bytes() == b"a = 1\r\nb = a <= 2\r\n"
        assert not compiled.exists()
    assert file.read_bytes() == b"a = 1\r\nb = a < 2\r\n"


def test_outcomes_tell_a_caught_mutant_from_one_that_did_not_build() -> None:
    passed = {"t::a": "passed", "t::b": "passed"}
    assert changed_mutation.outcome({"outcomes": passed}) == ("survived", "")
    assert changed_mutation.outcome({"outcomes": {**passed, "t::b": "failed"}}) == (
        "killed",
        "t::b",
    )
    assert changed_mutation.outcome({"outcomes": {"::calc": "failed"}}) == ("not_built", "")
    assert changed_mutation.outcome({"outcomes": {}}) == ("not_built", "")
    assert changed_mutation.outcome({"outcomes": {}, "timed_out": True}) == ("timed_out", "")


def test_the_summary_scores_caught_mutants_and_lists_the_survivors() -> None:
    a = Mutant("m.py", 2, "comparison", "if a >= 50:", "if a > 50:")
    b = Mutant("m.py", 3, "return", 'return "pass"', "return None")
    c = Mutant("m.py", 3, "constant", "x = 1", "x = 2")
    mutation = changed_mutation.summarize(
        [(a, "survived", ""), (b, "killed", "t::high"), (c, "timed_out", ""), (c, "not_built", "")],
        lines=4,
        minimum=80,
    )

    assert (
        mutation["killed"],
        mutation["survived"],
        mutation["timed_out"],
        mutation["not_built"],
    ) == (
        1,
        1,
        1,
        1,
    )
    assert (mutation["score"], mutation["lines"], mutation["lines_mutated"]) == (66.7, 4, 2)
    assert changed_mutation.survivor_items(mutation) == ["m.py:2: if a >= 50: → if a > 50:"]
    assert changed_mutation.mutation_line(mutation) == (
        "**Mutants:** the tests catch 2 of 3 mutant(s) of the changed lines (66.7%); "
        "1 survive: no test checks what those lines do."
    )
    findings = change_verifier.mutation_findings(mutation)
    assert [(f["code"], f["blocking"]) for f in findings] == [("changed_lines_not_checked", True)]
    assert "the minimum is 80%" in findings[0]["message"]
    noted = change_verifier.mutation_findings({**mutation, "minimum": 0})
    assert [(f["code"], f["blocking"]) for f in noted] == [("changed_lines_not_checked", False)]
    # Not asked for: nothing to say.
    assert change_verifier.mutation_findings(None) == []
    assert changed_mutation.mutation_line(None) == ""


def test_mutants_need_every_test_passing(tmp_path: Path) -> None:
    failing = {"counts": {"failed": 1}, "outcomes": {"t::a": "failed"}}

    def never() -> dict[str, object]:
        raise AssertionError("no mutant runs")

    mutation = changed_mutation.mutate_changed_lines(
        workspace=tmp_path, lines={"m.py": [1]}, head_run=failing, run=never, minimum=50
    )

    assert mutation["ran"] is False
    assert mutation["reason"] == "not every test passes on the change"
    assert changed_mutation.mutation_line(mutation) == (
        "**Mutants:** not run (not every test passes on the change)."
    )
    assert [f["code"] for f in change_verifier.mutation_findings(mutation)] == [
        "changed_lines_not_mutated"
    ]


def test_tests_that_failed_before_the_change_too_neither_stop_nor_kill_mutants(
    tmp_path: Path,
) -> None:
    (tmp_path / "m.py").write_text("x = 1 + 2\n", encoding="utf-8")
    failing = {
        "counts": {"failed": 1, "passed": 1},
        "outcomes": {"t::a": "failed", "t::b": "passed"},
    }
    runs = iter(
        [{"outcomes": {"t::a": "failed", "t::b": "passed"}}, {"outcomes": {"t::b": "failed"}}]
    )

    mutation = changed_mutation.mutate_changed_lines(
        workspace=tmp_path,
        lines={"m.py": [1]},
        head_run=failing,
        run=lambda mutant: next(runs),
        max_mutants=2,
        known_failures={"t::a"},
    )

    assert mutation["ran"] is True
    assert [item["outcome"] for item in mutation["mutants"]] == ["survived", "killed"]
    assert mutation["left_out"] == 1
    assert changed_mutation.mutation_line(mutation).endswith(
        "The 1 test(s) that failed before the change too were left out."
    )
    # A failure that is new on the change still stops them.
    assert not changed_mutation.mutate_changed_lines(
        workspace=tmp_path, lines={"m.py": [1]}, head_run=failing, run=lambda mutant: {}
    )["ran"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        # One mutant is allowed: the score is what is wrong here.
        ({"max_mutants": 1, "min_mutation_score": 101}, "--min-mutation-score"),
        ({"max_mutants": 0}, "--max-mutants"),
    ],
)
def test_the_options_are_checked(tmp_path: Path, kwargs: dict[str, float], message: str) -> None:
    with pytest.raises(change_verifier.ChangeError, match=message):
        change_verifier.verify_change(repo_root=tmp_path, head="HEAD", **kwargs)  # type: ignore[arg-type]


def test_the_mcp_tool_passes_the_options_and_returns_the_survivors() -> None:
    assert mcp_server._mutation_args({}) == []
    assert mcp_server._mutation_args(
        {"mutate": True, "max_mutants": 5, "min_mutation_score": 80}
    ) == [
        "--mutate",
        "--max-mutants",
        "5",
        "--min-mutation-score",
        "80.0",
    ]
    for bad in (
        {"mutate": "yes"},
        {"max_mutants": 0},
        {"max_mutants": True},
        {"min_mutation_score": 120},
    ):
        with pytest.raises(mcp_server.ToolError):
            mcp_server._mutation_args(bad)
    mutant = Mutant("m.py", 2, "comparison", "if a >= 50:", "if a > 50:")

    assert mcp_server._mutation(None) is None
    assert mcp_server._mutation(
        changed_mutation.summarize([(mutant, "survived", "")], lines=1)
    ) == {
        "ran": True,
        "score": 0.0,
        "survived": [
            {
                "path": "m.py",
                "line": 2,
                "before": "if a >= 50:",
                "after": "if a > 50:",
                # The test the survivor asks for.
                "hint": "test the boundary: inputs where the two sides are equal",
            }
        ],
        "reason": "",
    }


# --- end to end ---------------------------------------------------------------------------

GRADE = 'def grade(score):\n    return "fail"\n'
GRADED = (
    'def grade(score):\n    if score >= 50 and score <= 100:\n        return "pass"\n'
    '    return "fail"\n'
)
TEST = 'from grade import grade\n\n\ndef test_low():\n    assert grade(10) == "fail"\n'
TESTED = TEST + '\n\ndef test_high():\n    assert grade(80) == "pass"\n'


def _git(cwd: Path, *args: str) -> str:
    # Byte for byte, as the verifier reads git: text mode would drop the CRs of the files
    # Windows writes with CRLF line endings, and the diff would no longer apply to them.
    completed = subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
    )
    return decode_git_output(completed.stdout)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


def _patch(repo: Path, files: dict[str, str]) -> str:
    for path, text in files.items():
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    diff = _git(repo, "diff", "--cached")
    _git(repo, "reset", "-q", "--hard")
    return diff


def _survivors(report: dict[str, object]) -> list[str]:
    return changed_mutation.survivor_items(report["mutation"])  # type: ignore[arg-type]


@needs_coverage
def test_python_lines_the_tests_do_not_check_are_found_and_can_block(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "grade"\nversion = "0"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "src/grade/__init__.py": GRADE,
            "tests/test_grade.py": TEST,
        },
    )
    diff = _patch(repo, {"src/grade/__init__.py": GRADED, "tests/test_grade.py": TESTED})

    noted = change_verifier.verify_change(
        repo_root=repo, out_dir=tmp_path / "a", python=sys.executable, patch_text=diff, mutate=True
    )
    blocked = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "b",
        python=sys.executable,
        patch_text=diff,
        min_mutation_score=80,
        max_mutants=3,
    )

    assert noted["status"] == "VERIFIED", noted["reasons"]
    mutation = noted["mutation"]
    assert (mutation["killed"], mutation["survived"], mutation["not_built"]) == (3, 4, 0)
    # The tests check a low and a high score, never the edges at 50 and 100.
    assert _survivors(noted) == [
        "src/grade/__init__.py:2: if score >= 50 and score <= 100: → if score > 50 and score <= 100:",
        "src/grade/__init__.py:2: if score >= 50 and score <= 100: → if score >= 50 and score < 100:",
        "src/grade/__init__.py:2: if score >= 50 and score <= 100: → if score >= 51 and score <= 100:",
        "src/grade/__init__.py:2: if score >= 50 and score <= 100: → if score >= 50 and score <= 101:",
    ]
    killed = {
        item["after"]: item["test"] for item in mutation["mutants"] if item["outcome"] == "killed"
    }
    assert killed["return None"] == "tests.test_grade::test_high"
    assert killed["if score >= 50 or score <= 100:"] == "tests.test_grade::test_low"
    assert killed["if not (score >= 50 and score <= 100):"] in (
        "tests.test_grade::test_high",
        "tests.test_grade::test_low",
    )
    # Each mutant re-ran only the tests that ran its line: both for the `if`, test_high alone
    # for `return "pass"`.
    assert {(item["line"], item["tests"]) for item in mutation["mutants"]} in (
        {(2, 2), (3, 1)},
        {(2, 1), (3, 1)},
    )
    assert mutation["selected"] == 7
    assert "**Mutants:** the tests catch 3 of 7" in (
        tmp_path / "a" / "change-verification.md"
    ).read_text(encoding="utf-8")

    assert blocked["status"] == "REVIEW"
    assert blocked["reasons"][0].startswith("changed_lines_not_checked:")
    assert len(blocked["mutation"]["mutants"]) == 3
    predicate = json.loads((tmp_path / "b" / "change-verification.predicate.json").read_text())
    assert predicate["mutation"] == {
        "ran": True,
        "killed": 1,
        "survived": 2,
        "timed_out": 0,
        "not_built": 0,
        "score": 33.3,
        "minimum": 80.0,
        "not_started": 0,
        "unfinished": 0,
    }
    # Every mutant was put back: the repository and the change are untouched.
    assert not _git(repo, "status", "--porcelain")


@needs_coverage
def test_without_mutate_there_is_no_mutation(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "grade"\nversion = "0"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "src/grade/__init__.py": GRADE,
            "tests/test_grade.py": TEST,
        },
    )
    diff = _patch(repo, {"src/grade/__init__.py": GRADED, "tests/test_grade.py": TESTED})

    report = change_verifier.verify_change(
        repo_root=repo, out_dir=tmp_path / "out", python=sys.executable, patch_text=diff
    )

    assert report["mutation"] is None
    predicate = json.loads((tmp_path / "out" / "change-verification.predicate.json").read_text())
    assert predicate["mutation"] is None


GO_BASE = "package calc\n\nfunc Add(a, b int) int {\n\treturn a - b\n}\n"
GO_CHANGED = (
    "package calc\n\nfunc Add(a, b int) int {\n\treturn a + b\n}\n\n"
    "func Positive(n int) bool {\n\treturn n > 0\n}\n"
)
GO_TEST = (
    'package calc\n\nimport "testing"\n\n'
    "func TestAdd(t *testing.T) {\n\tif Add(2, 3) != 5 {\n\t\tt.Fatal(Add(2, 3))\n\t}\n}\n\n"
    "func TestPositive(t *testing.T) {\n\tif !Positive(5) || Positive(-5) {\n\t\tt.Fatal()\n\t}\n}\n"
)


@needs_go
def test_go_mutants_run_with_failfast(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "go.mod": "module example.com/calc\n\ngo 1.21\n",
            "calc.go": GO_BASE,
            "calc_test.go": GO_TEST.split("\n\nfunc TestPositive")[0] + "\n",
        },
    )
    diff = _patch(repo, {"calc.go": GO_CHANGED, "calc_test.go": GO_TEST})

    report = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        patch_text=diff,
        mutate=True,
    )

    assert report["status"] == "VERIFIED", report["reasons"]
    outcomes = {item["after"]: item["outcome"] for item in report["mutation"]["mutants"]}
    assert outcomes == {
        "return a - b": "killed",
        "return n >= 0": "survived",
        "return n > 1": "survived",
    }


@needs_node
def test_node_mutants_and_a_returned_value(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "package.json": '{"name": "c", "version": "1.0.0", "private": true}\n',
            "src/calc.mjs": "export function add(a, b) {\n  return a - b;\n}\n",
            "test/calc.test.mjs": 'import { test } from "node:test";\n'
            'import assert from "node:assert/strict";\n'
            'import { add } from "../src/calc.mjs";\n\n'
            'test("adds", () => {\n  assert.equal(add(2, 3), -1);\n});\n',
        },
    )
    diff = _patch(
        repo,
        {
            "src/calc.mjs": "export function add(a, b) {\n  return a + b;\n}\n\n"
            "export function positive(n) {\n  return n > 0;\n}\n",
            "test/calc.test.mjs": 'import { test } from "node:test";\n'
            'import assert from "node:assert/strict";\n'
            'import { add, positive } from "../src/calc.mjs";\n\n'
            'test("adds", () => {\n  assert.equal(add(2, 3), 5);\n});\n\n'
            'test("positive", () => {\n  assert.equal(positive(5), true);\n});\n',
        },
    )

    report = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        patch_text=diff,
        runner="node",
        test_args=["test/calc.test.mjs"],
        mutate=True,
        measure_coverage=False,
    )

    assert report["status"] == "VERIFIED", report["reasons"]
    outcomes = {
        (item["line"], item["after"].strip()): item["outcome"]
        for item in report["mutation"]["mutants"]
    }
    assert outcomes == {
        (2, "return undefined;"): "killed",
        (6, "return undefined;"): "killed",
        (2, "return a - b;"): "killed",
        (6, "return n >= 0;"): "survived",
        (6, "return n > 1;"): "survived",
    }


# --- annotations on the pull request's diff -------------------------------------------------


def test_annotations_mark_lines_no_test_checks_or_runs() -> None:
    survived = [
        {
            "path": "src/a.py",
            "line": 2,
            "before": "x >= 1",
            "after": "x > 1",
            "outcome": "survived",
        },
        {
            "path": "src/a.py",
            "line": 2,
            "before": "x >= 1",
            "after": "x >= 2",
            "outcome": "survived",
        },
        {"path": "src/a.py", "line": 3, "before": "y", "after": "None", "outcome": "killed"},
    ]
    report = {
        "mutation": {"mutants": survived},
        "changed_coverage": {"files": [{"path": "src/b, c.py", "not_run": [4, 5, 6, 9]}]},
    }

    assert change_verifier.github_annotations(report) == [
        "::warning file=src/a.py,line=2,title=No test checks this line::Every test still passes "
        "with this line changed to `x > 1` or `x >= 2`, so no test checks what it does. Add a "
        "test that fails on that change.",
        # Properties escape `,` and `:`.
        "::notice file=src/b%2C c.py,line=4,endLine=6,title=No test runs this code::"
        "No test runs changed lines 4-6 of this file.",
        "::notice file=src/b%2C c.py,line=9,endLine=9,title=No test runs this code::"
        "No test runs changed line 9 of this file.",
    ]
    assert change_verifier.github_annotations({"mutation": None, "changed_coverage": {}}) == []


def test_code_from_the_change_cannot_start_a_workflow_command() -> None:
    hostile = 'x = "100%"\n::error::pwned\r'
    report = {
        "mutation": {
            "mutants": [
                {"path": "a.py", "line": 1, "before": "", "after": hostile, "outcome": "survived"}
            ]
        }
    }

    [command] = change_verifier.github_annotations(report)

    assert "\n" not in command and "\r" not in command
    assert '`x = "100%25"%0A::error::pwned%0D`' in command


def test_annotations_stop_at_github_s_limit_per_step() -> None:
    mutants = [
        {"path": "a.py", "line": n, "before": "", "after": "x", "outcome": "survived"}
        for n in range(1, 30)
    ]
    files = [{"path": "b.py", "not_run": list(range(1, 60, 2))}]

    commands = change_verifier.github_annotations(
        {"mutation": {"mutants": mutants}, "changed_coverage": {"files": files}}
    )

    # GitHub shows 10 of each level per step; more would be dropped without a word.
    assert sum(c.startswith("::warning") for c in commands) == 10
    assert sum(c.startswith("::notice") for c in commands) == 10


def test_annotations_need_the_text_output() -> None:
    with pytest.raises(SystemExit):
        change_verifier.main(["--head", "HEAD", "--format", "json", "--github-annotations"])


# --- the tests a mutant re-runs -----------------------------------------------------------


def test_a_mutant_re_runs_only_the_tests_that_ran_its_line(tmp_path: Path) -> None:
    contexts = {
        "src/a.py": {
            3: {"tests/test_a.py::test_one", "tests/test_a.py::test_two[1]"},
            # At import, or in a fixture shared from before: every test may depend on it.
            1: {"", "tests/test_a.py::test_one"},
            8: {f"t::{n}" for n in range(200)},
            9: {f"t::{n}" for n in range(201)},
        }
    }
    # Up to 200 tests a selection runs; past that, the whole command.
    assert len(change_verifier.tests_for_line(contexts, "src/a.py", 8) or []) == 200

    assert change_verifier.tests_for_line(contexts, "src/a.py", 3) == [
        "tests/test_a.py::test_one",
        "tests/test_a.py::test_two[1]",
    ]
    for line in (1, 9, 42):
        assert change_verifier.tests_for_line(contexts, "src/a.py", line) is None
    assert change_verifier.tests_for_line(contexts, "src/b.py", 3) is None

    # The selection keeps the command's options and drops the tests it names.
    (tmp_path / "tests").mkdir()
    args = ["-k", "fast", "tests", "tests/test_a.py::test_one", "-m", "not slow", "--maxfail=2"]
    assert change_verifier._options(tmp_path, args) == [
        "-k",
        "fast",
        "-m",
        "not slow",
        "--maxfail=2",
    ]


CHILD_TEST = (
    "import subprocess, sys\n\nfrom grade import grade\n\n\n"
    "def test_low():\n    assert grade(10) == 'fail'\n\n\n"
    "def test_in_a_child_process():\n"
    "    out = subprocess.run([sys.executable, '-c', 'from grade import grade; print(grade(80))'],"
    " capture_output=True, text=True)\n"
    "    assert out.stdout.strip() == 'pass'\n"
)


@needs_coverage
def test_lines_a_test_runs_in_a_child_process_count_for_that_test(tmp_path: Path) -> None:
    if importlib.util.find_spec("coverage") is None or tuple(
        int(part) for part in __import__("coverage").__version__.split(".")[:2]
    ) < (7, 10):
        pytest.skip("needs coverage.py 7.10 or later")
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "grade"\nversion = "0"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "src/grade/__init__.py": GRADE,
            "tests/test_grade.py": TEST,
        },
    )
    diff = _patch(repo, {"src/grade/__init__.py": GRADED, "tests/test_grade.py": CHILD_TEST})

    report = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        patch_text=diff,
        mutate=True,
        max_mutants=2,
    )

    assert report["status"] == "VERIFIED", report["reasons"]
    # `return "pass"` runs only in the child process test_in_a_child_process starts: its
    # mutant re-runs that one test, which catches it.
    returned = next(item for item in report["mutation"]["mutants"] if item["line"] == 3)
    assert (returned["outcome"], returned["tests"], returned["test"]) == (
        "killed",
        1,
        "tests.test_grade::test_in_a_child_process",
    )


@needs_coverage
def test_a_selection_pytest_cannot_resolve_falls_back_to_the_whole_command(
    tmp_path: Path,
) -> None:
    # The project's pytest root is `app/`: the node ids the tests record are relative to it, so
    # from the repository root they name no file, and the mutant runs the whole command.
    repo = _repo(
        tmp_path,
        {
            "app/pytest.ini": "[pytest]\npythonpath = src\n",
            "app/src/grade/__init__.py": GRADE,
            "app/tests/test_grade.py": TEST,
        },
    )
    diff = _patch(repo, {"app/src/grade/__init__.py": GRADED, "app/tests/test_grade.py": TESTED})

    report = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        patch_text=diff,
        test_args=["app/tests"],
        mutate=True,
        max_mutants=2,
    )

    assert report["status"] == "VERIFIED", report["reasons"]
    mutants = report["mutation"]["mutants"]
    assert [(item["line"], item["outcome"], item["tests"]) for item in mutants] == [
        (2, "survived", None),
        (3, "killed", None),
    ]
    assert report["mutation"]["selected"] == 0


def test_go_mutants_run_the_packages_built_from_the_mutated_one() -> None:
    from sdetkit.go_tests import dependent_test_packages

    binaries = {".": {"."}, "calc": {"calc"}, "api": {"api", "calc"}, "lone": {"lone"}}

    assert dependent_test_packages(binaries, "calc/calc.go") == ["./api", "./calc"]
    assert dependent_test_packages(binaries, "main.go") == ["./"]
    assert dependent_test_packages(binaries, "vendorless/x.go") == []


@needs_go
def test_go_mutants_skip_packages_that_cannot_reach_the_change(tmp_path: Path) -> None:
    from sdetkit.go_tests import test_dependencies
    from sdetkit.isolated_proof_runner import _execution_environment

    repo = _repo(
        tmp_path,
        {
            "go.mod": "module example.com/m\n\ngo 1.21\n",
            "calc/calc.go": "package calc\n\nfunc Add(a, b int) int {\n\treturn a - b\n}\n",
            "calc/calc_test.go": 'package calc\n\nimport "testing"\n\n'
            "func TestAdd(t *testing.T) {\n\tif Add(2, 3) != -1 {\n\t\tt.Fatal()\n\t}\n}\n",
            "api/api.go": 'package api\n\nimport "example.com/m/calc"\n\n'
            "func Twice(a int) int { return calc.Add(a, a) }\n",
            "api/api_test.go": 'package api\n\nimport "testing"\n\n'
            "func TestTwice(t *testing.T) {\n\tif Twice(2) != 0 {\n\t\tt.Fatal()\n\t}\n}\n",
            "lone/lone_test.go": 'package lone\n\nimport "testing"\n\nfunc TestLone(t *testing.T) {}\n',
        },
    )
    assert test_dependencies(repo, _execution_environment()) == {
        "api": {"api", "calc"},
        "calc": {"calc"},
        "lone": {"lone"},
    }
    diff = _patch(
        repo,
        {
            "calc/calc.go": "package calc\n\nfunc Add(a, b int) int {\n\treturn a + b\n}\n",
            "calc/calc_test.go": 'package calc\n\nimport "testing"\n\n'
            "func TestAdd(t *testing.T) {\n\tif Add(2, 3) != 5 {\n\t\tt.Fatal()\n\t}\n}\n",
            "api/api_test.go": 'package api\n\nimport "testing"\n\n'
            "func TestTwice(t *testing.T) {\n\tif Twice(2) != 4 {\n\t\tt.Fatal()\n\t}\n}\n",
        },
    )

    report = change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        patch_text=diff,
        mutate=True,
    )

    assert report["status"] == "VERIFIED", report["reasons"]
    [mutant] = report["mutation"]["mutants"]
    # calc and api, whose test binary is built from calc; not lone.
    assert (mutant["after"].strip(), mutant["outcome"], mutant["tests"]) == (
        "return a - b",
        "killed",
        2,
    )


# --- the time budget ------------------------------------------------------------------------


@pytest.mark.parametrize(("first_check", "started"), [(0.0009, 1), (0.001, 0), (0.002, 0)])
def test_mutant_start_at_the_budget_boundary(
    tmp_path: Path, first_check: float, started: int
) -> None:
    source = "def add(a, b):\n    return a + b if a >= 0 else 0\n"
    (tmp_path / "calc.py").write_text(source, encoding="utf-8")
    # Start the budget, check the first candidate, then reach the deadline.
    ticks = iter((0.0, first_check))
    ran: list[int] = []

    def run(mutant: Mutant) -> dict[str, object]:
        ran.append(mutant.line)
        return {"outcomes": {"test_add": "passed"}}

    mutation = changed_mutation.mutate_changed_lines(
        workspace=tmp_path,
        lines={"calc.py": [2]},
        head_run={"outcomes": {"test_add": "passed"}},
        run=run,
        max_mutants=2,
        max_seconds=0.001,
        clock=lambda: next(ticks, max(first_check, 0.001)),
    )

    assert ran == [2] * started
    assert (len(mutation["mutants"]), mutation["not_started"]) == (started, 2 - started)
    assert any(
        finding["code"] == "changed_lines_not_mutated" and finding["blocking"] is True
        for finding in change_verifier.mutation_findings(mutation)
    )
    assert (tmp_path / "calc.py").read_text(encoding="utf-8") == source


def test_no_mutant_starts_once_the_time_budget_is_spent(tmp_path: Path) -> None:
    source = "".join(f"x{n} = {n} < y\n" for n in range(1, 6))
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    now = [0.0]
    ran: list[int] = []

    def run(mutant: Mutant) -> dict[str, object]:
        ran.append(mutant.line)
        now[0] += 40  # each mutant takes 40 seconds
        return {"outcomes": {"t::a": "failed"}}

    mutation = changed_mutation.mutate_changed_lines(
        workspace=tmp_path,
        lines={"m.py": [1, 2, 3, 4, 5]},
        head_run={"counts": {"failed": 0}, "outcomes": {"t::a": "passed"}},
        run=run,
        max_mutants=5,
        max_seconds=100,
        clock=lambda: now[0],
    )

    # 0 s, 40 s and 80 s are inside the budget; at 120 s no further mutant starts.
    assert ran == [1, 2, 3]
    assert (mutation["killed"], mutation["not_started"], mutation["max_seconds"]) == (3, 2, 100)
    assert changed_mutation.mutation_line(mutation) == (
        "**Mutants:** the tests catch 3 of 3 mutant(s) of the changed lines (100%). "
        "2 more did not run or finish: the 100-second budget ran out."
    )
    # No budget: all of them.
    unlimited = changed_mutation.mutate_changed_lines(
        workspace=tmp_path,
        lines={"m.py": [1, 2, 3, 4, 5]},
        head_run={"counts": {"failed": 0}, "outcomes": {"t::a": "passed"}},
        run=run,
        max_mutants=5,
        clock=lambda: now[0],
    )
    assert (unlimited["killed"], unlimited["not_started"]) == (5, 0)


def test_the_time_budget_is_checked_and_passed_through(tmp_path: Path) -> None:
    with pytest.raises(change_verifier.ChangeError, match="--max-mutation-seconds"):
        # An empty folder: were the check broken, the run would fail at once, not verify a
        # whole repository (a mutant of the check once hung the tests that way).
        change_verifier.verify_change(repo_root=tmp_path, head="HEAD", max_mutation_seconds=0)
    assert mcp_server._mutation_args({"mutate": True, "max_mutation_seconds": 300}) == [
        "--mutate",
        "--max-mutation-seconds",
        "300",
    ]
    for bad in (0, -5, True, "300"):
        with pytest.raises(mcp_server.ToolError):
            mcp_server._mutation_args({"max_mutation_seconds": bad})
    parsed = change_verifier.build_parser().parse_args(
        ["--head", "x", "--max-mutation-seconds", "90"]
    )
    assert parsed.max_mutation_seconds == 90.0


def test_a_mutant_the_budget_cut_short_tells_nothing() -> None:
    assert changed_mutation.outcome({"timed_out": True, "unfinished": True}) == ("unfinished", "")
    # A hang within the mutant's own timeout is still caught.
    assert changed_mutation.outcome({"timed_out": True, "unfinished": False}) == ("timed_out", "")
    a = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    mutation = changed_mutation.summarize(
        [(a, "killed", "t::a"), (a, "unfinished", "")], lines=1, max_seconds=60, not_started=2
    )

    # Neither caught nor surviving: the score is 1 of 1.
    assert (mutation["score"], mutation["unfinished"]) == (100.0, 1)
    assert changed_mutation.mutation_line(mutation).endswith(
        "3 more did not run or finish: the 60-second budget ran out."
    )


def test_a_budget_cuts_a_mutant_s_timeout_to_what_is_left() -> None:
    # No budget: the mutant's own timeout, and a run it ends is a hang, which counts as caught.
    assert change_verifier.budget_timeout(90, None, 1000.0) == (90, False)
    # Plenty left: the mutant's own timeout.
    assert change_verifier.budget_timeout(90, 420, 100.0) == (90, False)
    # 30 s left: the run gets 30 s, and if they end it, it is unfinished, not caught.
    assert change_verifier.budget_timeout(90, 420, 390.0) == (30, True)
    # Spent: still a second, never zero or less.
    assert change_verifier.budget_timeout(90, 420, 419.6) == (1, True)
    assert change_verifier.budget_timeout(90, 420, 500.0) == (1, True)


def test_the_summary_says_so_when_the_budget_left_no_mutant_finished() -> None:
    a = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    cut = changed_mutation.summarize([(a, "unfinished", "")], lines=1, max_seconds=5, not_started=3)

    assert changed_mutation.mutation_line(cut) == (
        "**Mutants:** none finished: the 5-second budget ran out (4 did not run or finish)."
    )
    # No mutant at all (a change no test runs): nothing to say.
    assert changed_mutation.mutation_line(changed_mutation.summarize([], lines=0)) == ""


def test_the_next_action_names_the_lines_the_tests_miss() -> None:
    findings = [
        {"code": "changed_lines_not_run", "items": ["src/a.py:8-9", "src/b.py:1-2"]},
        {
            "code": "changed_lines_not_checked",
            "items": [
                "src/a.py:2: x >= 50 → x > 50",
                "src/a.py:2: x >= 50 → x >= 51",
                "src/a.py:3: y → None",
                "src/c.py:1: a → b",
                "src/c.py:4: a → b",
            ],
        },
    ]

    action = change_verifier._next_action("VERIFIED", findings)

    assert action.startswith("Read the change itself")
    assert action.endswith(
        "Then add tests for the changed lines no test runs (src/a.py:8-9, src/b.py:1-2) and the "
        "changed lines no test checks (src/a.py:2, src/a.py:3, src/c.py:1 and 1 more)."
    )
    # Nothing missing, or a change that breaks tests: the action alone.
    assert change_verifier._next_action("VERIFIED", []) == change_verifier._next_action("VERIFIED")
    assert "add tests" not in change_verifier._next_action("FAILED", findings)


def test_every_kind_of_mutant_has_a_hint_and_the_annotation_gives_it() -> None:
    assert set(changed_mutation.HINTS) == set(changed_mutation.KINDS)
    mutants = [
        {
            "path": "a.py",
            "line": 2,
            "before": "x >= 1",
            "after": "x > 1",
            "outcome": "survived",
            "hint": changed_mutation.HINTS["comparison"],
        },
        {
            "path": "a.py",
            "line": 2,
            "before": "x >= 1",
            "after": "x >= 2",
            "outcome": "survived",
            "hint": changed_mutation.HINTS["constant"],
        },
    ]

    [command] = change_verifier.github_annotations({"mutation": {"mutants": mutants}})

    assert command.endswith(
        "Add a test that fails on that change: test the boundary: inputs where the two sides are "
        "equal; test at the constant itself, where it and the next number differ."
    )


def test_the_report_has_a_table_of_every_mutant() -> None:
    mutation = {
        "mutants": [
            {
                "path": "a.py",
                "line": 2,
                "after": "if x > 50:",
                "outcome": "survived",
                "test": "",
                "hint": changed_mutation.HINTS["comparison"],
            },
            {
                "path": "a.py",
                "line": 3,
                "after": "return None",
                "outcome": "killed",
                "test": "tests.test_a::test_high",
                "hint": changed_mutation.HINTS["return"],
            },
            {
                "path": "b.js",
                "line": 1,
                "after": "x = a || b | c",
                "outcome": "not_built",
                "test": "",
                "hint": "",
            },
        ]
    }

    table = change_verifier._mutants_table(mutation)

    assert table[:4] == [
        "## Mutants",
        "",
        "| Line | Changed to | Outcome | Caught by / test to add |",
        "| --- | --- | --- | --- |",
    ]
    assert table[4] == (
        "| `a.py:2` | `if x > 50:` | **survived** | test the boundary: inputs where the two "
        "sides are equal |"
    )
    assert table[5] == "| `a.py:3` | `return None` | caught | `tests.test_a::test_high` |"
    # A `|` in the code would end the cell.
    assert table[6] == "| `b.js:1` | `x = a \\|\\| b \\| c` | did not build |  |"
    assert change_verifier._mutants_table(None) == []
    assert change_verifier._mutants_table({"mutants": []}) == []


# A test that fails before and after the change (a service the machine lacks) and runs the
# changed line too; it sorts before the others, so with -x it would stop every mutant's run.
NEEDS_SERVICE = (
    "from grade import grade\n\n\n"
    "def test_against_the_service():\n    grade(60)\n    raise RuntimeError('no service')\n"
)


@needs_coverage
def test_mutants_run_past_tests_that_failed_before_the_change(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "grade"\nversion = "0"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "src/grade/__init__.py": GRADE,
            "tests/test_a_service.py": NEEDS_SERVICE,
            "tests/test_grade.py": TEST,
        },
    )
    diff = _patch(repo, {"src/grade/__init__.py": GRADED, "tests/test_grade.py": TESTED})

    report = change_verifier.verify_change(
        repo_root=repo, out_dir=tmp_path / "a", python=sys.executable, patch_text=diff, mutate=True
    )

    assert report["tests"]["comparison"]["still_failing"] == [  # type: ignore[index]
        "tests.test_a_service::test_against_the_service"
    ]
    mutation = report["mutation"]
    assert mutation["ran"] is True, mutation["reason"]
    # The same mutants caught and missed as with no failing test at all.
    assert (mutation["killed"], mutation["survived"], mutation["left_out"]) == (3, 4, 1)
    assert {item["test"] for item in mutation["mutants"] if item["outcome"] == "killed"} == {
        "tests.test_grade::test_high",
        "tests.test_grade::test_low",
    }
    assert not _git(repo, "status", "--porcelain")


# A changed line that runs on import, outside any test: its mutants run the whole suite, with -x.
MARKED = (
    "PASS_MARK = 40\n\n\ndef grade(score):\n    return 'pass' if score >= PASS_MARK else 'fail'\n"
)
BOUNDARY = (
    "from grade import grade\n\n\n"
    "def test_boundary():\n    assert grade(50) == 'pass'\n    assert grade(49) == 'fail'\n"
)


@needs_coverage
def test_mutants_run_past_a_test_module_that_never_imports(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "grade"\nversion = "0"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "src/grade/__init__.py": MARKED,
            # A dependency the machine lacks; it sorts first, so with -x it would end every
            # mutant's run before a test ran.
            "tests/test_a_optional.py": "import a_dependency_not_installed\n",
            "tests/test_grade.py": BOUNDARY,
        },
    )
    diff = _patch(repo, {"src/grade/__init__.py": MARKED.replace("40", "50")})

    report = change_verifier.verify_change(
        repo_root=repo, out_dir=tmp_path / "a", python=sys.executable, patch_text=diff, mutate=True
    )

    assert report["tests"]["comparison"]["still_failing"] == ["::tests.test_a_optional"]  # type: ignore[index]
    mutation = report["mutation"]
    assert mutation["ran"] is True, mutation["reason"]
    assert mutation["left_out"] == 1
    assert mutation["killed"] >= 1 and mutation["survived"] == 0, mutation["mutants"]
    assert {item["test"] for item in mutation["mutants"]} == {"tests.test_grade::test_boundary"}
    assert not _git(repo, "status", "--porcelain")


@pytest.mark.parametrize("gap", ["not_started", "unfinished", "not_built", "timed_out", "no_score"])
def test_a_minimum_score_requires_complete_mutation_evidence(gap: str) -> None:
    mutant = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    results = [] if gap == "no_score" else [(mutant, "killed", "t::a")]
    if gap in {"unfinished", "not_built", "timed_out"}:
        results.append((mutant, gap, ""))
    run = changed_mutation.summarize(
        results, lines=1, minimum=80, not_started=int(gap == "not_started"), max_seconds=1
    )
    findings = change_verifier.mutation_findings(run)
    assert [(f["code"], f["blocking"]) for f in findings] == [("changed_lines_not_mutated", True)]
    assert "80%" in findings[0]["message"]
    assert "rerun" in findings[0]["message"].lower()


def test_complete_mutation_score_at_the_minimum_is_accepted() -> None:
    mutant = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    run = changed_mutation.summarize([(mutant, "killed", "t::a")], lines=1, minimum=100)
    assert change_verifier.mutation_findings(run) == []


def test_rounded_mutation_display_cannot_meet_a_higher_minimum() -> None:
    mutant = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    run = changed_mutation.summarize(
        [(mutant, "killed", "t::a"), (mutant, "killed", "t::b"), (mutant, "survived", "")],
        lines=1,
        minimum=66.7,
    )
    assert run["score"] == 66.7
    assert change_verifier.mutation_findings(run)[0]["blocking"] is True
    assert change_verifier.mutation_findings({**run, "minimum": 66.6})[0]["blocking"] is False


def test_a_requested_mutation_run_with_no_time_for_any_attempt_is_incomplete() -> None:
    run = changed_mutation.summarize([], lines=1, max_seconds=0.001, not_started=2)
    assert change_verifier.mutation_findings(run)[0]["blocking"] is True
