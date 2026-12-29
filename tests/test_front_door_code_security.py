"""The `code_security` lane: `sdetkit security scan` wrapped as a lane (PRODUCT_PLAN.md 2.2).

It runs the scan on the project and reads its findings: an error is a blocker, a warning major,
and info-level findings (debug prints and the like) one minor finding per rule, with a count.
Four warn rules are code smells, not risks a change ships (Q5): an empty `except`, a write to
an absolute path, a path join with an input-like name and a high-entropy literal are minor too,
one finding per rule. By plan 3.3 a blocker fails the lane and a major finding makes it `review`.

The planted credential is assembled at run time, so this file holds none.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import code_security
from sdetkit.gates.security_gate import scan_repo
from sdetkit.repo_model import build_repo_model

AWS_KEY = "".join(("AKIA", "Q7XK2MPL", "4ZRW9TBN"))


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(code_security.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_code_security() -> None:
    assert lane.LANES["code_security"] is code_security.LANE


def test_a_clean_project_reads_passed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/calc.py": "def add(a, b):\n    return a + b\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    assert record["findings"] == []


def test_a_committed_key_in_any_language_fails_the_lane_at_its_line(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"web/config.js": f"// cfg\nconst key = '{AWS_KEY}';\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    [finding] = record["findings"]
    assert finding["severity"] == "blocker"
    assert finding["location"] == {"file": "web/config.js", "line": 2}
    assert finding["rule_id"] == "security.SEC_SECRET_PATTERN"
    assert "AWS access key" in finding["message"]


def test_a_dangerous_call_is_a_blocker_with_the_scan_s_suggestion(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {"app.py": "import subprocess\n\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n"},
    )

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if "SUBPROCESS_SHELL" in f["rule_id"])
    assert finding["severity"] == "blocker"
    assert finding["location"] == {"file": "app.py", "line": 5}
    assert "shell=False" in finding["fix"]
    assert record["status"] == lane.FAILED


def test_info_findings_are_one_minor_finding_per_rule(tmp_path: Path) -> None:
    body = "".join(f"def f{i}():\n    print({i})\n\n\n" for i in range(5))
    root = _project(tmp_path / "p", {"src/pkg/mod.py": body})

    record = _run(root, tmp_path)

    [info] = record["findings"]
    assert info["severity"] == "minor"
    assert info["rule_id"] == "security.SEC_DEBUG_PRINT"
    assert info["message"].startswith("5 info-level findings")
    assert info["evidence"].count("src/pkg/mod.py:") == 5
    assert record["status"] == lane.PASSED


def test_one_info_finding_reads_in_the_singular(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/pkg/mod.py": "def f():\n    print(1)\n"})

    record = _run(root, tmp_path)

    [info] = record["findings"]
    assert info["message"].startswith("1 info-level finding: ")


def test_a_scan_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", {"a.py": "x = 1\n"})
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []


# One file per code-smell rule, each the shape the scan reports (Q5).
SMELLS = {
    "SEC_EMPTY_EXCEPT": "def f(g):\n    try:\n        g()\n    except Exception:\n        pass\n",
    "SEC_POTENTIAL_UNSAFE_WRITE": "def f():\n    with open('/srv/out.txt', 'w') as h:\n"
    "        h.write('x')\n",
    "SEC_POTENTIAL_PATH_TRAVERSAL": "import os\n\n\ndef f(base, filename):\n"
    "    return os.path.join(base, filename)\n",
    "SEC_HIGH_ENTROPY_STRING": 'CHECKSUM = "q8Xv2LmZ4pR7tN1kW9bC3yH6"\n',
}


@pytest.mark.parametrize("rule", sorted(SMELLS))
def test_a_code_smell_is_one_minor_finding_and_the_lane_passes(rule: str, tmp_path: Path) -> None:
    # Three of a kind, as on a real project: one minor finding with the count, not three majors.
    body = "\n\n".join(SMELLS[rule] for _ in range(3))
    root = _project(tmp_path / "p", {"lib/mod.py": SMELLS[rule], "lib/more.py": body})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    [finding] = record["findings"]
    assert finding["rule_id"] == f"security.{rule}"
    assert finding["severity"] == "minor"
    assert finding["message"].startswith("4 warn-level findings")
    assert record["status"] == lane.PASSED


def _sri(algorithm: str, data: bytes) -> str:
    return f"{algorithm}-" + base64.b64encode(hashlib.new(algorithm, data).digest()).decode()


def test_lockfile_integrity_values_are_not_secrets(tmp_path: Path) -> None:
    # commander's package-lock.json gave 216 high-entropy findings, one per `integrity`.
    sha512 = [_sri("sha512", f"package-{i}".encode()) for i in range(3)]
    sha1 = _sri("sha1", b"old-package")
    lock = "".join(
        f'    "node_modules/p{i}": {{\n      "integrity": "{value}"\n    }},\n'
        for i, value in enumerate([*sha512, sha1])
    )
    root = _project(
        tmp_path / "p",
        {
            "package-lock.json": '{\n  "packages": {\n' + lock + "  }\n}\n",
            "yarn.lock": f'p0@^1.0.0:\n  version "1.0.0"\n  integrity {sha512[0]}\n',
            "pnpm-lock.yaml": f"packages:\n  p0@1.0.0:\n    resolution: {{integrity: {sha512[1]}}}\n",
        },
    )

    record = _run(root, tmp_path)

    assert record["findings"] == []
    assert record["status"] == lane.PASSED


def test_a_known_vulnerable_pin_stays_a_blocker(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"requirements.txt": "pyyaml==5.3.1\n"})

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if f["rule_id"] == "security.SEC_DEP_VULN")
    assert finding["severity"] == "blocker"
    assert record["status"] == lane.FAILED


def test_a_warn_rule_that_is_not_a_code_smell_stays_major(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {"lib/digest.py": "import hashlib\n\n\ndef f(b):\n    return hashlib.md5(b)\n"},
    )

    record = _run(root, tmp_path)

    [finding] = record["findings"]
    assert finding["rule_id"] == "security.SEC_WEAK_HASH"
    assert finding["severity"] == "major"
    assert record["status"] == lane.LANE_REVIEW


_GENERATOR = """
def _source(name):
    lines = ["def method():", "    return 1"]
    return "\\n".join(lines), {}

def _build(source, scope, target=None):
    code = compile(source, "<generated>", "exec")
    eval(code, scope, target)

def add_method(cls):
    source, namespace = _source(cls.__name__)
    _build(source, namespace)
    cls.method = namespace["method"]
"""

_FIXTURES = """
import example
import pickle
import pytest

@pytest.fixture(name="mod", params=(example,))
def module(request):
    return request.param

@pytest.mark.parametrize("extra", [pytest.param("", id="root"), ".api"])
def test_exports(mod, extra):
    exec(f"from {mod.__name__}{extra} import *")

class TestVersions:
    OLD = b"fixture"

    @pytest.mark.parametrize(("blob", "version"), [(OLD, 1), (b"next", 2)])
    def test_compat(self, blob, version):
        assert pickle.loads(blob).version == version

def test_roundtrip(obj):
    saved = pickle.dumps(obj)
    with replacement():
        assert pickle.loads(saved) == obj

class Example:
    pass

def test_legacy():
    obj = Example()
    legacy = b"old" + obj.__module__.encode() + b"record"
    assert pickle.loads(legacy) == obj
"""


def test_generated_methods_and_local_test_data_need_review(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/build.py": _GENERATOR, "tests/test_api.py": _FIXTURES})
    errors = [f for f in scan_repo(root) if f.severity == "error"]
    assert len(errors) == 5 and all(f.counted for f in errors)
    record = _run(root, tmp_path)
    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.LANE_REVIEW
    findings = [f for f in record["findings"] if f["severity"] == "major"]
    assert len(findings) == 5
    assert {(f["location"]["file"], f["location"]["line"]) for f in findings} == {
        (f.path, f.line) for f in errors
    }
    assert all("review" in f["evidence"].lower() for f in findings)


def test_unknown_data_still_blocks_even_beside_a_fixture(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {
            "src/build.py": _GENERATOR + "\n_build(external(), {})\n",
            "src/other.py": "def load(blob):\n    return pickle.loads(blob)\n",
            "tests/test_values.py": """
def test_mixed(obj, other):
    local = pickle.dumps(obj)
    assert pickle.loads(local) == obj
    pickle.loads(other)
    exec(other)
    saved = pickle.dumps(obj)
    saved = other
    pickle.loads(saved)

@pytest.mark.parametrize("data", [b"known", other])
def test_external(data):
    pickle.loads(data)
""",
        },
    )
    assert sum(bool(f.review_reason) for f in scan_repo(root)) == 1
    record = _run(root, tmp_path)
    assert record["status"] == lane.FAILED
    assert [f["location"]["line"] for f in record["findings"] if f["severity"] == "major"] == [4]
    assert {
        (f["location"]["file"], f["location"]["line"])
        for f in record["findings"]
        if f["severity"] == "blocker"
    } == {
        ("src/build.py", 8),
        ("src/other.py", 2),
        ("tests/test_values.py", 5),
        ("tests/test_values.py", 6),
        ("tests/test_values.py", 9),
        ("tests/test_values.py", 13),
    }


@pytest.mark.parametrize(
    "source",
    [
        _GENERATOR.replace(
            "_build(source, namespace)", "source = other\n    _build(source, namespace)"
        ),
        _GENERATOR.replace('lines = ["def method():", "    return 1"]', "lines = other"),
        _GENERATOR.replace('lines = ["def method():", "    return 1"]', "lines = [name]"),
        _GENERATOR + "\nrun = _build\n",
        _GENERATOR.replace("    code = compile", "    source = other\n    code = compile"),
        """
def test_nested(obj):
    data = pickle.dumps(obj)
    def load(data):
        return pickle.loads(data)
""",
        """
def test_unknown(obj):
    data = obj.__module__.encode()
    return pickle.loads(data)
""",
        _FIXTURES.split("class TestVersions")[0].replace("mod, extra", "extra"),
        _FIXTURES.split("class TestVersions")[0].replace("    exec", "    extra = other\n    exec"),
    ],
)
def test_unproven_context_remains_an_error(tmp_path: Path, source: str) -> None:
    root = _project(tmp_path / "p", {"tests/test_example.py": source})
    [error] = [f for f in scan_repo(root) if f.severity == "error"]
    assert error.counted and not error.review_reason


def test_review_requires_an_error_and_a_specific_python_reason() -> None:
    item = {
        "path": "checks.py",
        "line": 2,
        "rule_id": "SEC_DANGEROUS_EVAL",
        "severity": "error",
        "review_reason": "Review the generated code and its namespace.",
    }
    for change in (
        {"path": "checks.js"},
        {"severity": "critical"},
        {"review_reason": True},
        {"review_reason": " "},
        {"rule_id": "SEC_SECRET_PATTERN"},
    ):
        [finding] = code_security._findings([{**item, **change}])
        assert finding["severity"] == "blocker"


def test_review_does_not_change_the_standalone_scan_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from sdetkit import cli

    root = _project(tmp_path / "p", {"src/generate.py": _GENERATOR})
    rc = cli.main(
        ["security", "scan", "--root", str(root), "--format", "json", "--fail-on", "high"]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert report["counts"]["error"] == 1
    [finding] = report["findings"]
    assert finding["severity"] == "error" and finding["counted"] is True
    assert finding["review_reason"]


def test_local_and_unknown_on_the_same_line_are_judged_individually(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {
            "tests/test_two.py": """
def test_both(original, other):
    saved = pickle.dumps(original)
    assert pickle.loads(saved) == pickle.loads(other)
"""
        },
    )
    record = _run(root, tmp_path)
    assert record["status"] == lane.FAILED
    assert [
        f["severity"]
        for f in record["findings"]
        if f["rule_id"] == "security.SEC_INSECURE_DESERIALIZATION"
    ] == ["major", "blocker"]


@pytest.mark.parametrize("use_generated", [True, False])
def test_compiler_forwarding_needs_generated_lines_at_every_caller(
    tmp_path: Path, use_generated: bool
) -> None:
    source = (
        _GENERATOR
        + """
def _forward(script, namespace):
    _build(script, namespace)

def more_methods(namespace, other):
    lines = ["def method():", "    return 2"]
    _forward("\\n".join(lines), namespace)
"""
    )
    if not use_generated:
        source = source.replace('"\\n".join(lines), namespace', "other, namespace")
    root = _project(tmp_path / "p", {"module.py": source})
    [error] = [f for f in scan_repo(root) if f.severity == "error"]
    assert bool(error.review_reason) is use_generated
    result = _run(root, tmp_path)
    assert result["status"] == (lane.LANE_REVIEW if use_generated else lane.FAILED)
