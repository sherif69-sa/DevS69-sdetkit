"""One repository model shared by gate, doctor, init and fit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, fit, repo_adoption, repo_model
from sdetkit.adoption_surface import core as surface_core
from sdetkit.gates import gate, gate_config

FIXTURES = Path(__file__).parent / "fixtures" / "adoption_repos"


def _write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_one_walk_matches_what_rglob_found(tmp_path: Path) -> None:
    for rel in (
        "pkg/a.py",
        "pkg/sub/b.py",
        "node_modules/dep/c.py",
        ".git/hooks/d.py",
        "tests/fixtures/sample/e.py",
        "build/lib/f.py",
        "Makefile",
    ):
        _write(tmp_path, rel)

    assert surface_core.walk_matching(tmp_path, "*.py") == ["pkg/a.py", "pkg/sub/b.py"]
    assert surface_core.walk_matching(tmp_path, "sub/*.py") == ["pkg/sub/b.py"]
    assert surface_core.walk_matching(tmp_path, "Makefile") == ["Makefile"]


def test_other_checkouts_inside_the_repository_are_not_part_of_it(tmp_path: Path) -> None:
    node_suite = json.dumps({"scripts": {"test": "node --test"}})
    _write(tmp_path, "pyproject.toml", '[project]\nname = "shop"\n')
    _write(tmp_path, "src/shop/__init__.py")
    _write(tmp_path, "tests/test_shop.py", "def test_ok():\n    assert True\n")
    # A git worktree, as Claude Code keeps them: its `.git` is a file.
    _write(tmp_path, ".claude/worktrees/bold/.git", "gitdir: ../../../.git/worktrees/bold\n")
    _write(tmp_path, ".claude/worktrees/bold/web/package.json", node_suite)
    # A clone inside the clone: its `.git` is a folder.
    _write(tmp_path, "scratch/clone/.git/HEAD", "ref: refs/heads/main\n")
    _write(tmp_path, "scratch/clone/go.mod", "module example.com/clone\n\ngo 1.21\n")
    _write(tmp_path, "scratch/clone/clone_test.go", "package clone\n")
    # A submodule `.gitmodules` names is part of the checkout, as before.
    _write(tmp_path, ".gitmodules", '[submodule "ui"]\n\tpath = ui\n\turl = ../ui.git\n')
    _write(tmp_path, "ui/.git", "gitdir: ../.git/modules/ui\n")
    _write(tmp_path, "ui/package.json", node_suite)

    files = surface_core.walk_files(tmp_path)
    model = repo_model.build_repo_model(tmp_path)

    assert not [path for path in files if path.startswith((".claude/", "scratch/"))]
    assert "ui/package.json" in files
    assert "go" not in model.languages
    assert [suite.step_id for suite in model.non_python_suites()] == [
        "tests:javascript_typescript:ui"
    ]


def test_a_discovery_pass_walks_each_root_once(tmp_path: Path) -> None:
    _write(tmp_path, "a.py")
    with surface_core.shared_walk():
        first = surface_core.walk_files(tmp_path)
        _write(tmp_path, "b.py")
        assert surface_core.walk_files(tmp_path) == first
    assert surface_core.walk_files(tmp_path) == ("a.py", "b.py")


def test_the_model_reads_each_ecosystem_and_its_test_chain() -> None:
    go = repo_model.build_repo_model(FIXTURES / "go_module")
    cpp = repo_model.build_repo_model(FIXTURES / "cpp_operator_proof")
    nested = repo_model.build_repo_model(FIXTURES / "mixed_nested_go_workspaces")
    jenkins = repo_model.build_repo_model(FIXTURES / "jenkins_java")

    assert go.languages == ("go",)
    assert go.has_python is False
    assert [suite.step_id for suite in go.test_suites] == ["tests:go"]
    # A C++ suite configures and builds before it tests.
    assert cpp.test_suites[0].commands == (
        "cmake --preset ci",
        "cmake --build --preset ci",
        "ctest --preset ci",
    )
    assert [suite.working_directory for suite in nested.test_suites] == [
        "services/api",
        "services/worker",
    ]
    # Commands read out of a CI file are evidence, not a second suite.
    assert [suite.step_id for suite in jenkins.test_suites] == ["tests:java"]
    assert jenkins.ci_systems == ("jenkins",)


def test_test_fixtures_are_not_the_repository() -> None:
    model = repo_model.build_repo_model(Path(__file__).parents[1])

    assert model.languages == ("python",)
    assert [suite.step_id for suite in model.test_suites] == ["tests:python"]


def test_a_suite_never_runs_outside_the_repository() -> None:
    commands = [
        {
            "surface": "go",
            "purpose": "test",
            "confidence": "high",
            "command": "go test ./...",
            "source": {"working_directory": directory},
        }
        for directory in ("../elsewhere", "/abs", "svc")
    ]

    suites = repo_model._test_suites(commands, ("go",))

    assert [suite.working_directory for suite in suites] == ["svc"]


def _go_repo(tmp_path: Path) -> Path:
    _write(tmp_path, "go.mod", "module example.com/x\n\ngo 1.21\n")
    _write(tmp_path, "x.go", "package x\n")
    # A test/ directory used to make the gate run pytest in a Go repository.
    _write(tmp_path, "test/data.txt", "fixture\n")
    return tmp_path


def _gate_fast(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    *args: str,
    rc: int = 0,
    installed: bool = True,
) -> tuple[int, dict[str, Any], list[list[str]]]:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        calls.append(cmd)
        stdout = (
            '{"Action":"pass","Package":"example.com/x","Test":"TestX"}' if "-json" in cmd else ""
        )
        return {"cmd": cmd, "rc": rc, "ok": rc == 0, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name: f"/usr/bin/{name}" if installed else None
    )
    code = gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json", *args])
    return code, json.loads(capsys.readouterr().out), calls


def test_gate_runs_a_go_repository_s_own_tests_not_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, calls = _gate_fast(monkeypatch, capsys, _go_repo(tmp_path))

    assert code == 0
    assert calls == [
        ["go", "test", "-json", "-count=1", "./..."],
        ["go", "test", "-json", "-count=1", "-shuffle=2026", "./..."],
    ]
    skipped = {item["id"]: item["reason"] for item in payload["skipped_steps"]}
    assert skipped["pytest"] == "no Python detected (repository languages: go)"
    assert payload["repo"] == {
        "languages": ["go"],
        "ci_systems": [],
        "test_suites": ["tests:go"],
    }
    assert payload["verdict"]["decision"] == "SHIP"


def test_a_failing_suite_blocks_and_names_its_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, calls = _gate_fast(monkeypatch, capsys, _go_repo(tmp_path), rc=1)

    assert code == 2
    assert calls == [["go", "test", "-json", "-count=1", "./..."]]
    assert payload["failed_steps"] == ["tests:go"]
    assert payload["next_action"]["next_command"] == "go test -json -count=1 ./..."
    assert payload["verdict"]["decision"] == "NO_SHIP"


def test_a_suite_that_cannot_run_here_fails_the_gate_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """google/uuid on a machine without Go: the gate exited 0 and its next action said to go
    on to the release, though no test ran. A missing Python tool already exits 2."""
    code, payload, calls = _gate_fast(monkeypatch, capsys, _go_repo(tmp_path), installed=False)

    assert code == 2
    assert calls == []
    assert (payload["ok"], payload["failed_steps"]) == (False, [])
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"] == ["tests:go did not run: go is not installed"]
    assert payload["next_action"] == {
        "decision": "NOT_RUN",
        "classification": "environment",
        "first_failure": "tests:go did not run: go is not installed",
        "affected_file": "",
        "next_command": "Install the missing tools and re-run: python -m sdetkit gate fast",
        "authority": "review-first",
    }


def test_leaving_the_suites_out_keeps_a_missing_tool_from_failing_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, calls = _gate_fast(
        monkeypatch, capsys, _go_repo(tmp_path), "--skip", "tests", installed=False
    )

    assert (code, calls, payload["ok"]) == (0, [], True)


@pytest.mark.parametrize("flags", [("--no-tests",), ("--skip", "tests"), ("--profile", "adoption")])
def test_suites_can_be_left_out(
    flags: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, payload, calls = _gate_fast(monkeypatch, capsys, _go_repo(tmp_path), *flags)

    assert not any(cmd[:1] == ["go"] for cmd in calls)
    assert payload["verdict"]["decision"] != "NOT_RUN"


def test_gate_release_keeps_a_fast_gate_that_proved_nothing_from_shipping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    not_run = gate.build_verdict(source="gate fast", decision="NOT_RUN", reasons=["x"])

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        stdout = json.dumps({"verdict": not_run}) if "gate" in cmd else ""
        return {"cmd": cmd, "rc": 0, "ok": True, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)

    assert gate.main(["release", "--root", str(tmp_path), "--format", "json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert "gate fast: NOT_RUN" in payload["verdict"]["reasons"]


def test_a_failing_chain_stops_and_keeps_the_failing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        ok = cmd[0] != "make"
        return {"cmd": cmd, "rc": 0 if ok else 2, "ok": ok, "stdout": cmd[0], "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)

    result = gate._run_chain([["cmake", "."], ["make"], ["ctest"]], cwd=tmp_path)

    assert result["ok"] is False
    assert [step["cmd"][0] for step in result["chain"]] == ["cmake", "make"]
    assert result["stdout"] == "make"


def test_doctor_accepts_ci_on_any_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\n")
    _write(
        tmp_path,
        ".gitlab-ci.yml",
        "lint:\n  script:\n    - ruff check .\n"
        "audit:\n  script:\n    - pip-audit -r requirements.txt\n"
        "tests:\n  script:\n    - pytest -q\n",
    )
    monkeypatch.chdir(tmp_path)

    doctor.main(["--ci", "--only", "ci_workflows", "--format", "json"])

    data = json.loads(capsys.readouterr().out)
    assert data["ci_missing"] == []
    assert data["checks"]["ci_workflows"]["ok"] is True


def test_doctor_still_names_what_ci_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path, "Jenkinsfile", "pipeline { stages { stage('t') { steps { sh 'mvn test' } } } }\n"
    )
    monkeypatch.chdir(tmp_path)

    doctor.main(["--ci", "--only", "ci_workflows", "--format", "json"])

    data = json.loads(capsys.readouterr().out)
    assert data["ci_missing"] == ["quality", "security"]
    messages = [item["message"] for item in data["checks"]["ci_workflows"]["evidence"]]
    assert "linter or formatter" in messages[0]


def _maven_ci(root: Path, step: str, goal: str = "") -> None:
    _write(
        root,
        "pom.xml",
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        f"<build><defaultGoal>{goal}</defaultGoal></build></project>",
    )
    _write(
        root,
        ".github/workflows/maven.yml",
        "name: Build\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        f"    steps:\n      - {step}\n",
    )


def test_doctor_recognizes_the_default_quality_goal_in_maven_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _maven_ci(
        tmp_path,
        "run: mvn --errors --show-version --batch-mode --no-transfer-progress",
        "clean verify apache-rat:check japicmp:cmp checkstyle:check spotbugs:check pmd:check",
    )
    monkeypatch.chdir(tmp_path)
    doctor.main(["--ci", "--only", "ci_workflows", "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["ci_missing"] == ["security"]
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("checkstyle",)


@pytest.mark.parametrize(
    ("command", "tools"),
    [
        ("mvn", ("checkstyle",)),
        ("mvn -B -e -V -ntp -U -DskipTests -Dcolor=always", ("checkstyle",)),
        ("mvn -T 2 --define project=example -D checkstyle.skip=false", ("checkstyle",)),
        ("mvn -B verify spotless:check", ("spotless",)),
        ("mvn org.apache.maven.plugins:maven-checkstyle-plugin:3.5.0:check", ("checkstyle",)),
        ("mvn unrelated:checkstyle:check", ()),
        ("mvn checkstyle:check spotless:check -Dcheckstyle.skip", ("spotless",)),
        ("mvn -P checkstyle:check test", ()),
        ("mvn -B test", ()),
        ("mvn -B test # TODO checkstyle:check", ()),
        ("mvn -Dnote=checkstyle:check validate", ()),
        ("mvn test -D checkstyle:check", ()),
        ("mvn spotless:apply checkstyle:checkstyle", ()),
        ("mvn -Dcheckstyle.skip", ()),
        ("mvn -Dcheckstyle.skip=true checkstyle:check", ()),
        ("mvn -Dspotless.check.skip=true spotless:check", ()),
        ("mvn -v", ()),
        ("mvn --version", ()),
        ("mvn --help", ()),
        ("mvn --unknown-flag", ()),
        ("mvn ${{ matrix.goals }}", ()),
        ("mvn $GOALS", ()),
        ("echo checkstyle:check", ()),
        ("echo 'mvn spotless:check'", ()),
        ("echo no # mvn checkstyle:check", ()),
        ("mvn test || echo checkstyle:check", ()),
        ("cd sub && mvn", ()),
    ],
)
def test_doctor_only_credits_checks_requested_by_a_maven_run(
    tmp_path: Path, command: str, tools: tuple[str, ...]
) -> None:
    _maven_ci(tmp_path, f"run: {command}", "clean checkstyle:check")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == tools


def test_doctor_scopes_maven_wrapper_and_alternate_pom_to_the_workflow_directory(
    tmp_path: Path,
) -> None:
    _maven_ci(tmp_path, "run: mvn test", "checkstyle:check")
    _write(tmp_path, "lib/mvnw", "#!/bin/sh\n")
    _write(tmp_path, "lib/pom.xml", "<project/>")
    _write(
        tmp_path,
        "lib/sub module/build.xml",
        "<project><build><defaultGoal>spotless:check</defaultGoal></build></project>",
    )
    _write(
        tmp_path,
        ".github/workflows/maven.yml",
        """defaults:
  run:
    working-directory: nowhere
jobs:
  build:
    defaults:
      run:
        working-directory: lib
    steps:
      - run: >-
          ./mvnw -B -DskipTests
          -f "sub module/build.xml"
      - run: mvn -B test
        working-directory: .
""",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("spotless",)


@pytest.mark.parametrize("flag", ["-f other", "--file other/pom.xml", "--file=other/pom.xml"])
def test_doctor_uses_the_selected_maven_pom_instead_of_the_root(tmp_path: Path, flag: str) -> None:
    _maven_ci(tmp_path, f"run: mvn {flag} -B", "checkstyle:check")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()
    _write(
        tmp_path,
        "other/pom.xml",
        "<project><build><defaultGoal>spotless:check</defaultGoal></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("spotless",)


@pytest.mark.parametrize(
    "pom",
    [
        "<project/>",
        "<project><build><defaultGoal>checkstyle:check</defaultGoal>",
        "<project><!-- <build><defaultGoal>checkstyle:check</defaultGoal></build> --></project>",
        "<project><profiles><profile><build><defaultGoal>spotless:check</defaultGoal></build>"
        "</profile></profiles></project>",
        "<project><build><plugins><plugin><artifactId>maven-checkstyle-plugin</artifactId>"
        "</plugin></plugins></build></project>",
        '<!DOCTYPE project [<!ENTITY goal "checkstyle:check">]>'
        "<project><build><defaultGoal>&goal;</defaultGoal></build></project>",
    ],
)
def test_doctor_ignores_unusable_or_unrelated_maven_configuration(tmp_path: Path, pom: str) -> None:
    _maven_ci(tmp_path, "run: mvn -B")
    _write(tmp_path, "pom.xml", pom)
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


def test_doctor_ignores_non_commands_and_unresolved_maven_directories(tmp_path: Path) -> None:
    _maven_ci(tmp_path, "run: mvn -B", "checkstyle:check")
    _write(
        tmp_path,
        ".github/workflows/maven.yml",
        """name: Run checkstyle:check
jobs:
  verify:
    steps:
      - name: spotless:check
        run: mvn test
      - run: mvn
        working-directory: ${{ matrix.directory }}
      - run: mvn -f ../pom.xml
      - run: mvn --file=/pom.xml
      - run: ./mvnw -B
      - run: |
          # mvn checkstyle:check
          echo 'spotless:check'
""",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


@pytest.mark.parametrize(
    "step",
    [
        "if: false\n        run: mvn -B",
        "if: ${{ false }}\n        run: mvn checkstyle:check",
        "run: mvn -f ../pom.xml checkstyle:check",
        "run: mvn -f unknown.xml checkstyle:check",
        "run: mvn -fn checkstyle:check",
        "run: mvn\n        env:\n          MAVEN_ARGS: test",
        "run: mvn\n        env:\n          MAVEN_ARGS: -Dcheckstyle.skip",
        "run: |\n          export MAVEN_ARGS=test\n          mvn",
        "run: |\n          cat <<EOF\n          mvn checkstyle:check\n          EOF",
    ],
)
def test_doctor_rejects_disabled_or_unresolved_maven_runs(tmp_path: Path, step: str) -> None:
    _maven_ci(tmp_path, step, "checkstyle:check")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


def test_doctor_does_not_guess_maven_goals_when_project_arguments_can_override(
    tmp_path: Path,
) -> None:
    _maven_ci(tmp_path, "run: mvn -B", "checkstyle:check")
    _write(tmp_path, ".mvn/maven.config", "-Dcheckstyle.skip=true\n")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


def test_doctor_maven_directory_override_and_continued_command(tmp_path: Path) -> None:
    _maven_ci(
        tmp_path,
        "run: |\n          mvn -B \\\n            -DskipTests # $CI\n        working-directory: lib",
        "checkstyle:check",
    )
    _write(
        tmp_path,
        "lib/pom.xml",
        "<project><build><defaultGoal>spotless:check</defaultGoal></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("spotless",)


def test_doctor_keeps_non_maven_quality_and_security_evidence(tmp_path: Path) -> None:
    _maven_ci(tmp_path, "run: mvn test", "checkstyle:check")
    _write(
        tmp_path,
        ".github/workflows/lint.yml",
        """jobs:
  verify:
    steps:
      - run: ./gradlew spotlessCheck
      - run: ruff check .
      - run: pip-audit
""",
    )
    model = repo_model.build_repo_model(tmp_path)
    assert model.ci_quality_tools() == ("ruff", "spotless")
    assert model.ci_security_tools() == ("pip-audit", "pip_audit")


def test_doctor_preserves_non_maven_ci_action_evidence(tmp_path: Path) -> None:
    _write(tmp_path, "build.gradle", "plugins { id 'java' }\n")
    _write(
        tmp_path,
        ".github/workflows/lint.yml",
        "jobs:\n  lint:\n    steps:\n      - uses: ./actions/checkstyle\n",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("checkstyle",)


def test_doctor_maven_ignores_logging_and_checks_the_next_command(tmp_path: Path) -> None:
    _maven_ci(
        tmp_path,
        'run: |\n          echo "spotless:check $CI"\n          mvn -B',
        "checkstyle:check",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("checkstyle",)


@pytest.mark.parametrize("step", ["run: mvn -B", "run: mvn checkstyle:check spotless:check"])
def test_doctor_honors_maven_skip_properties(tmp_path: Path, step: str) -> None:
    _maven_ci(tmp_path, step)
    _write(
        tmp_path,
        "pom.xml",
        "<project><properties><checkstyle.skip>true</checkstyle.skip>"
        "<spotless.check.skip>false</spotless.check.skip></properties>"
        "<build><defaultGoal>checkstyle:check spotless:check</defaultGoal></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("spotless",)


def test_doctor_honors_maven_skip_properties_in_ci_environment(tmp_path: Path) -> None:
    _maven_ci(
        tmp_path,
        "run: mvn -B\n        env:\n          MAVEN_OPTS: -Xmx1g -Dcheckstyle.skip=true",
        "checkstyle:check spotless:check",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ("spotless",)


@pytest.mark.parametrize(
    "command",
    [
        "./gradlew test --exclude-task checkstyleMain",
        "gradle check -x :lib:spotlessCheck",
        "gradle checkstyleMain --exclude-task=checkstyleMain",
    ],
)
def test_doctor_does_not_credit_an_excluded_gradle_check(tmp_path: Path, command: str) -> None:
    _write(
        tmp_path,
        ".github/workflows/build.yaml",
        f"jobs:\n  build:\n    steps:\n      - run: {command}\n",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("<properties><checkstyle.skip>true</checkstyle.skip></properties>", ("checkstyle",)),
        ("<properties><checkstyle.skip>false</checkstyle.skip></properties>", ("checkstyle",)),
    ],
)
def test_maven_command_property_overrides_the_pom(
    tmp_path: Path, extra: str, expected: tuple[str, ...]
) -> None:
    _maven_ci(tmp_path, "run: mvn -Dcheckstyle.skip=false")
    _write(
        tmp_path,
        "pom.xml",
        f"<project>{extra}<build><defaultGoal>checkstyle:check</defaultGoal></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == expected


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("-B", ("checkstyle",)),
        ("-Pci", ()),
        ("--activate-profiles=ci", ()),
        ("-Pci -Dcheckstyle.skip=false", ("checkstyle",)),
    ],
)
def test_maven_quality_only_reads_the_selected_profile_properties(
    tmp_path: Path, args: str, expected: tuple[str, ...]
) -> None:
    _maven_ci(tmp_path, f"run: mvn {args}")
    _write(
        tmp_path,
        "pom.xml",
        "<project><profiles><profile><id>ci</id><properties><checkstyle.skip>true</checkstyle.skip>"
        "</properties></profile></profiles><build><defaultGoal>checkstyle:check</defaultGoal></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == expected


@pytest.mark.parametrize(
    ("plugin", "skip", "expected"),
    [
        ("maven-checkstyle-plugin", "true", ()),
        ("maven-checkstyle-plugin", "false", ("checkstyle",)),
        ("maven-surefire-plugin", "true", ("checkstyle",)),
    ],
)
def test_maven_quality_respects_only_the_matching_plugin_skip(
    tmp_path: Path, plugin: str, skip: str, expected: tuple[str, ...]
) -> None:
    _maven_ci(tmp_path, "run: mvn -B")
    _write(
        tmp_path,
        "pom.xml",
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        "<build><defaultGoal>checkstyle:check</defaultGoal><plugins><plugin>"
        "<groupId>org.apache.maven.plugins</groupId>"
        f"<artifactId>{plugin}</artifactId><configuration><skip>{skip}</skip></configuration>"
        "</plugin></plugins></build></project>",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == expected


@pytest.mark.parametrize("config", ["maven.config", "jvm.config"])
def test_maven_quality_reads_launcher_flags_near_the_selected_pom(
    tmp_path: Path, config: str
) -> None:
    _maven_ci(tmp_path, "run: mvn -B -f sub", "checkstyle:check")
    _write(tmp_path, "sub/pom.xml", (tmp_path / "pom.xml").read_text(encoding="utf-8"))
    _write(tmp_path, f"sub/.mvn/{config}", "-Dcheckstyle.skip=true\n")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


def test_maven_quality_needs_a_pom_even_with_an_explicit_goal(tmp_path: Path) -> None:
    _write(
        tmp_path,
        ".github/workflows/build.yml",
        "jobs:\n  build:\n    steps:\n      - run: mvn checkstyle:check\n",
    )
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("run: mvn -B\n        env:\n          JAVA_TOOL_OPTIONS: -Dcheckstyle.skip=true", ()),
        ("run: mvn -B\n        env:\n          MAVEN_ARGS: -B", ("checkstyle",)),
        ("run: mvn checkstyle:check -Dcheckstyle.failOnViolation=false", ()),
        ("run: mvn -B\n        continue-on-error: true", ()),
        ("uses: reviewdog/action-checkstyle@v1", ("checkstyle",)),
        ("if: false\n        uses: reviewdog/action-checkstyle@v1", ()),
        ("uses: third-party/action-checkstyle@v1", ()),
        ("run: gradle --dry-run checkstyleMain", ()),
        ("run: ./gradlew -m spotlessCheck", ()),
        ("run: gradle help --task checkstyleMain", ()),
        ("run: gradle spotlessApply", ()),
        ("run: ./gradlew :sub:checkstyleMain", ("checkstyle",)),
        ("run: checkstyle --version", ()),
        ("run: checkstyle -h", ()),
        ("run: checkstyle -c checks.xml src", ("checkstyle",)),
    ],
)
def test_doctor_credits_only_a_configured_java_check(
    tmp_path: Path, step: str, expected: tuple[str, ...]
) -> None:
    _maven_ci(tmp_path, step, "checkstyle:check")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == expected


def test_doctor_does_not_use_a_directory_as_the_default_maven_file(tmp_path: Path) -> None:
    _write(
        tmp_path,
        ".github/workflows/build.yml",
        "jobs:\n  build:\n    steps:\n      - run: mvn checkstyle:check\n",
    )
    _write(tmp_path, "pom.xml/pom.xml", "<project/>")
    assert repo_model.build_repo_model(tmp_path).ci_quality_tools() == ()


def test_init_reports_the_repository_it_scaffolds(tmp_path: Path) -> None:
    payload = repo_adoption.build_init_payload(_go_repo(tmp_path), preset="enterprise_python")

    assert payload["repo_model"]["languages"] == ["go"]
    assert "Python CI" in payload["warnings"][0]
    assert payload["detected"]["has_test_command"] is True
    assert all("quality.sh" not in step for step in payload["next_commands"])
    assert payload["next_commands"][0].startswith("python -m sdetkit gate fast")
    rendered = repo_adoption.render_init_payload(payload, fmt="text")
    assert "test suite tests:go: go test ./..." in rendered


def test_init_has_no_warning_for_a_python_repository(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\n")

    assert repo_adoption.build_init_payload(tmp_path, preset="enterprise_python")["warnings"] == []


def test_fit_reads_the_repository(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert fit.main(["--root", str(_go_repo(tmp_path)), "--format", "json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["inputs"]["repo_size"] == "small"
    assert payload["repo"]["test_suites"] == ["tests:go"]
    assert payload["next_steps"][0].startswith("No CI system was detected")
    assert not any("gate-decision-summary" in step for step in payload["next_steps"])
