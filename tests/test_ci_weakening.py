"""What a change weakens in CI (`sdetkit.ci_weakening`): one case for each rule and each file
type it reads, and the changes that must stay quiet. Only what the change itself does counts:
the state the project was already in is never blamed on it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from sdetkit import ci_weakening
from sdetkit.ci_weakening import ChangedFile

GHA = ".github/workflows/ci.yml"

WORKFLOW = """\
name: CI
on:
  push:
    branches: [main]
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Install
        run: python -m pip install -e ".[test]"
      - name: Lint
        run: ruff check .
      - name: Types
        run: mypy src
      - name: Test
        run: python -m pytest -q
      - name: Upload
        uses: actions/upload-artifact@v4
        with:
          name: report
          path: report.xml
  deploy:
    runs-on: ubuntu-latest
    needs: test
    steps:
      - uses: actions/checkout@v4
      - run: ./deploy.sh
"""
LINT_STEP = "      - name: Lint\n        run: ruff check .\n"
TYPES_STEP = "      - name: Types\n        run: mypy src\n"
TEST_STEP = "      - name: Test\n        run: python -m pytest -q\n"
TEST_RUN = "        run: python -m pytest -q\n"
UPLOAD_USES = "        uses: actions/upload-artifact@v4\n"

GITLAB = """\
stages: [test, deploy]
lint:
  stage: test
  script:
    - ruff check .
test:
  stage: test
  script:
    - pip install -e ".[test]"
    - pytest -q
deploy:
  stage: deploy
  script:
    - ./deploy.sh
"""

JENKINS = """\
pipeline {
    agent any
    stages {
        stage('Lint') {
            steps {
                sh 'ruff check .'
            }
        }
        stage('Test') {
            steps {
                sh 'python -m pytest -q'
            }
        }
        stage('Deploy') {
            steps {
                sh './deploy.sh'
            }
        }
    }
}
"""
JENKINS_TEST_STAGE = """\
        stage('Test') {
            steps {
                sh 'python -m pytest -q'
            }
        }
"""

MAKEFILE = """\
PYTHON ?= python3

.PHONY: test lint clean

lint:
\truff check .

test:
\t$(PYTHON) -m pytest -q

clean:
\t-rm -rf build
"""

PACKAGE = """\
{
  "name": "app",
  "version": "1.0.0",
  "scripts": {
    "build": "tsc -p .",
    "lint": "eslint .",
    "test": "jest",
    "clean": "rimraf dist"
  }
}
"""

TOX = """\
[tox]
envlist = py312, lint

[testenv]
deps = pytest
commands =
    pytest -q {posargs}

[testenv:lint]
deps = ruff
commands = ruff check .
"""

NOXFILE = """\
import nox


@nox.session
def tests(session):
    session.install("-e", ".[test]")
    session.run("pytest", "-q", *session.posargs)


@nox.session
def lint(session):
    session.install("ruff")
    session.run("ruff", "check", ".")
"""


def _found(path: str, before: str | None, after: str | None) -> list[dict[str, Any]]:
    return ci_weakening.weakening([ChangedFile(path, path, before, after)])


def _codes(found: list[dict[str, Any]]) -> list[str]:
    return [finding["code"] for finding in found]


def _evidence(found: list[dict[str, Any]], code: str) -> list[dict[str, Any]]:
    assert _codes(found) == [code], found
    return list(found[0]["evidence"])


def _swap(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new)


# --- ci_failure_ignored -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "mechanism", "line"),
    [
        ("        run: python -m pytest -q || true\n", "|| true", 18),
        ("        run: python -m pytest -q || :\n", "|| :", 18),
        ("        run: python -m pytest -q || exit 0\n", "|| exit 0", 18),
        ("        run: python -m pytest -q || echo failed\n", "|| echo failed", 18),
        (
            "        run: |\n          set +e\n          python -m pytest -q\n          echo done\n",
            "set +e before it",
            19,
        ),
        (
            "        run: python -m pytest -q\n        continue-on-error: true\n",
            "continue-on-error: true on the step",
            19,
        ),
        (
            "        run: python -m pytest -q\n        continue-on-error: ${{ true }}\n",
            "continue-on-error: true on the step",
            19,
        ),
        (
            "        run: python -m pytest -q | tee test.log\n",
            "| tee without pipefail",
            18,
        ),
        (
            "        run: |\n          python -m pytest -q && echo passed\n          echo done\n",
            "&& after it: a failure there does not stop the script",
            19,
        ),
        ("        run: bash -c 'python -m pytest -q || true'\n", "|| true", 18),
    ],
)
def test_a_workflow_test_step_that_now_ignores_failure_is_flagged(
    step: str, mechanism: str, line: int
) -> None:
    found = _found(GHA, WORKFLOW, _swap(WORKFLOW, TEST_RUN, step))

    [evidence] = _evidence(found, "ci_failure_ignored")
    assert evidence["path"] == GHA
    assert evidence["line"] == line
    assert evidence["what"] == f"tests now ignore failure ({mechanism})"
    assert evidence["before"] == "python -m pytest -q"
    assert evidence["after"].startswith(("python -m pytest -q", "bash -c"))


def test_a_job_that_now_continues_on_error_is_flagged_for_each_check_it_runs() -> None:
    after = _swap(
        WORKFLOW,
        "  test:\n    runs-on: ubuntu-latest\n",
        "  test:\n    runs-on: ubuntu-latest\n    continue-on-error: true\n",
    )

    evidence = _evidence(_found(GHA, WORKFLOW, after), "ci_failure_ignored")

    assert [(item["line"], item["what"]) for item in evidence] == [
        (9, "the linter now ignores failure (continue-on-error: true on the job)"),
        (9, "the type checker now ignores failure (continue-on-error: true on the job)"),
        (9, "tests now ignore failure (continue-on-error: true on the job)"),
    ]


@pytest.mark.parametrize(
    ("old", "new", "what"),
    [
        (
            "run: ruff check .\n",
            "run: ruff check . --exit-zero\n",
            "the linter now ignores failure (--exit-zero)",
        ),
        (
            "run: mypy src\n",
            "run: mypy src || true\n",
            "the type checker now ignores failure (|| true)",
        ),
        (
            'run: python -m pip install -e ".[test]"\n',
            'run: python -m pip install -e ".[test]" && python -m build || true\n',
            "",
        ),
    ],
)
def test_a_linter_or_a_type_checker_that_now_ignores_failure_is_flagged(
    old: str, new: str, what: str
) -> None:
    found = _found(GHA, WORKFLOW, _swap(WORKFLOW, old, new))

    if not what:
        # A new advisory build is a new check, not a weakened one.
        assert found == []
        return
    [evidence] = _evidence(found, "ci_failure_ignored")
    assert evidence["what"] == what


def test_a_build_that_now_ignores_failure_is_flagged() -> None:
    before = _swap(WORKFLOW, "run: mypy src\n", "run: python -m build\n")
    after = _swap(before, "run: python -m build\n", "run: python -m build || true\n")

    [evidence] = _evidence(_found(GHA, before, after), "ci_failure_ignored")

    assert evidence["what"] == "the build now ignores failure (|| true)"


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "what", "line"),
    [
        (
            ".gitlab-ci.yml",
            GITLAB,
            "    - pytest -q\n",
            "    - pytest -q || true\n",
            "tests now ignore failure (|| true)",
            10,
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "test:\n  stage: test\n",
            "test:\n  stage: test\n  allow_failure: true\n",
            "tests now ignore failure (allow_failure: true on the job)",
            8,
        ),
        (
            "Jenkinsfile",
            JENKINS,
            "sh 'python -m pytest -q'",
            "sh 'python -m pytest -q || true'",
            "tests now ignore failure (|| true)",
            11,
        ),
        (
            "Jenkinsfile",
            JENKINS,
            "sh 'python -m pytest -q'",
            "sh '''\n                    set +e\n                    python -m pytest -q\n"
            "                    echo done\n                '''",
            "tests now ignore failure (set +e before it)",
            12,
        ),
        (
            "Makefile",
            MAKEFILE,
            "\t$(PYTHON) -m pytest -q\n",
            "\t-$(PYTHON) -m pytest -q\n",
            "tests now ignore failure (- prefix)",
            9,
        ),
        (
            "Makefile",
            MAKEFILE,
            "\t$(PYTHON) -m pytest -q\n",
            "\t$(PYTHON) -m pytest -q || true\n",
            "tests now ignore failure (|| true)",
            9,
        ),
        (
            "Makefile",
            MAKEFILE,
            "\t$(PYTHON) -m pytest -q\n",
            "\t$(PYTHON) -m pytest -q; true\n",
            "tests now ignore failure (; true)",
            9,
        ),
        (
            "package.json",
            PACKAGE,
            '"test": "jest"',
            '"test": "jest || true"',
            "tests now ignore failure (|| true)",
            7,
        ),
        (
            "package.json",
            PACKAGE,
            '"test": "jest"',
            '"test": "jest; exit 0"',
            "tests now ignore failure (; exit 0)",
            7,
        ),
        (
            "package.json",
            PACKAGE,
            '"lint": "eslint ."',
            '"lint": "eslint . || true"',
            "the linter now ignores failure (|| true)",
            6,
        ),
        (
            "tox.ini",
            TOX,
            "    pytest -q {posargs}\n",
            "    - pytest -q {posargs}\n",
            "tests now ignore failure (- prefix)",
            7,
        ),
        (
            "tox.ini",
            TOX,
            "[testenv:lint]\ndeps = ruff\n",
            "[testenv:lint]\ndeps = ruff\nignore_outcome = true\n",
            "the linter now ignores failure (ignore_outcome = true)",
            11,
        ),
        (
            "noxfile.py",
            NOXFILE,
            'session.run("pytest", "-q", *session.posargs)',
            'session.run("pytest", "-q", *session.posargs, success_codes=[0, 1])',
            "tests now ignore failure (success_codes=[0, 1])",
            7,
        ),
    ],
)
def test_a_check_that_now_ignores_failure_is_flagged_in_each_file_type(
    path: str, before: str, old: str, new: str, what: str, line: int
) -> None:
    [evidence] = _evidence(_found(path, before, _swap(before, old, new)), "ci_failure_ignored")

    assert (evidence["path"], evidence["line"], evidence["what"]) == (path, line, what)


def test_ignore_outcome_in_the_base_env_reaches_every_env_that_inherits_it() -> None:
    after = _swap(
        TOX, "[testenv]\ndeps = pytest\n", "[testenv]\ndeps = pytest\nignore_outcome = true\n"
    )

    evidence = _evidence(_found("tox.ini", TOX, after), "ci_failure_ignored")

    assert [(item["line"], item["what"]) for item in evidence] == [
        (6, "tests now ignore failure (ignore_outcome = true)"),
        (6, "the linter now ignores failure (ignore_outcome = true)"),
    ]


def test_a_dash_prefix_shows_in_the_makefile_evidence() -> None:
    after = _swap(MAKEFILE, "\t$(PYTHON) -m pytest -q\n", "\t-$(PYTHON) -m pytest -q\n")

    [evidence] = _evidence(_found("Makefile", MAKEFILE, after), "ci_failure_ignored")

    # The recipe as make runs it: its variables expanded.
    assert (evidence["before"], evidence["after"]) == (
        "python3 -m pytest -q",
        "-python3 -m pytest -q",
    )


# --- ci_check_removed -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "what", "line", "text"),
    [
        (
            GHA,
            WORKFLOW,
            TEST_STEP,
            "",
            "tests no longer run (job test, step Test)",
            18,
            "python -m pytest -q",
        ),
        (
            GHA,
            WORKFLOW,
            LINT_STEP,
            "",
            "the linter no longer runs (job test, step Lint)",
            14,
            "ruff check .",
        ),
        (
            GHA,
            WORKFLOW,
            TYPES_STEP,
            "",
            "the type checker no longer runs (job test, step Types)",
            16,
            "mypy src",
        ),
        (
            GHA,
            WORKFLOW,
            TEST_RUN,
            '        run: echo "tests are skipped for now"\n',
            "tests no longer run (job test, step Test)",
            18,
            "python -m pytest -q",
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            'test:\n  stage: test\n  script:\n    - pip install -e ".[test]"\n    - pytest -q\n',
            "",
            "tests no longer run (job test)",
            10,
            "pytest -q",
        ),
        (
            "Jenkinsfile",
            JENKINS,
            JENKINS_TEST_STAGE,
            "",
            "tests no longer run (stage Test)",
            11,
            "python -m pytest -q",
        ),
        (
            "Makefile",
            MAKEFILE,
            "test:\n\t$(PYTHON) -m pytest -q\n",
            'test:\n\t@echo "tests are skipped for now"\n',
            "tests no longer run (target test)",
            9,
            "python3 -m pytest -q",
        ),
        (
            "package.json",
            PACKAGE,
            '"test": "jest"',
            '"test": "echo skip"',
            "tests no longer run (script test)",
            7,
            "jest",
        ),
        (
            "tox.ini",
            TOX,
            "\n[testenv:lint]\ndeps = ruff\ncommands = ruff check .\n",
            "",
            "the linter no longer runs (env lint)",
            11,
            "ruff check .",
        ),
        (
            "noxfile.py",
            NOXFILE,
            '    session.run("pytest", "-q", *session.posargs)\n',
            '    session.log("tests are skipped for now")\n',
            "tests no longer run (session tests)",
            7,
            'session.run("pytest", "-q", *session.posargs)',
        ),
    ],
)
def test_a_removed_check_that_nothing_replaces_is_flagged_in_each_file_type(
    path: str, before: str, old: str, new: str, what: str, line: int, text: str
) -> None:
    [evidence] = _evidence(_found(path, before, _swap(before, old, new)), "ci_check_removed")

    # The line is where the check was, in the file as it stood before the change.
    assert evidence == {
        "path": path,
        "line": line,
        "what": what,
        "before": text,
        "after": "(removed)",
    }


@pytest.mark.parametrize(
    ("path", "before", "old"),
    [
        ("Makefile", MAKEFILE, "test:\n\t$(PYTHON) -m pytest -q\n"),
        ("package.json", PACKAGE, '    "test": "jest",\n'),
    ],
)
def test_a_deleted_target_or_script_is_left_to_the_ci_that_calls_it(
    path: str, before: str, old: str
) -> None:
    # CI that runs `make test` or `npm test` fails when the target or the script is gone.
    assert _found(path, before, _swap(before, old, "")) == []


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "line", "after"),
    [
        (
            GHA,
            WORKFLOW,
            TEST_RUN,
            "        run: |\n          exit 0\n          python -m pytest -q\n",
            18,
            "python -m pytest -q (line 20, after exit 0 at line 19)",
        ),
        (
            # A command of unknown content that never runs does not stand for the tests.
            GHA,
            WORKFLOW,
            TEST_RUN,
            "        run: |\n          exit 0\n          $TEST_CMD\n          python -m pytest -q\n",
            18,
            "python -m pytest -q (line 21, after exit 0 at line 19)",
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "    - pytest -q\n",
            "    - exit 0\n    - pytest -q\n",
            10,
            "pytest -q (line 11, after exit 0 at line 10)",
        ),
        (
            "Jenkinsfile",
            JENKINS,
            "sh 'python -m pytest -q'",
            "sh 'exit 0; python -m pytest -q'",
            11,
            "python -m pytest -q (line 11, after exit 0 at line 11)",
        ),
        (
            "Makefile",
            MAKEFILE,
            "\t$(PYTHON) -m pytest -q\n",
            "\texit 0; $(PYTHON) -m pytest -q\n",
            9,
            "python3 -m pytest -q (line 9, after exit 0 at line 9)",
        ),
    ],
)
def test_a_check_after_an_exit_that_always_ends_its_script_no_longer_runs(
    path: str, before: str, old: str, new: str, line: int, after: str
) -> None:
    [evidence] = _evidence(_found(path, before, _swap(before, old, new)), "ci_check_removed")

    assert (evidence["line"], evidence["after"]) == (line, after)
    assert evidence["what"].startswith("tests no longer run (")


@pytest.mark.parametrize(
    "script",
    [
        # After the tests, or only when something holds.
        "python -m pytest -q\n          exit 0\n",
        '[ -n "$SKIP" ] && exit 0\n          python -m pytest -q\n',
        'if [ -n "$SKIP" ]; then exit 0; fi\n          python -m pytest -q\n',
        "test -f .skip || python -m pytest -q\n          exit 0\n",
        # In a subshell, a pipeline or a function: only that ends.
        "(exit 0)\n          python -m pytest -q\n",
        "exit 0 | cat\n          python -m pytest -q\n",
        "skip() { exit 0; }\n          python -m pytest -q\n",
        # Written, not run.
        "echo exit 0\n          python -m pytest -q\n",
        "# exit 0\n          python -m pytest -q\n",
    ],
)
def test_an_exit_the_tests_still_run_past_is_quiet(script: str) -> None:
    after = _swap(WORKFLOW, TEST_RUN, "        run: |\n          " + script)

    assert _found(GHA, WORKFLOW, after) == []


def test_a_makefile_exit_on_its_own_line_ends_only_that_line() -> None:
    # make runs each line of a recipe in a shell of its own.
    after = _swap(MAKEFILE, "\t$(PYTHON) -m pytest -q\n", "\texit 0\n\t$(PYTHON) -m pytest -q\n")

    assert _found("Makefile", MAKEFILE, after) == []


def test_an_exit_that_was_already_there_is_not_blamed_on_the_change() -> None:
    before = _swap(WORKFLOW, TEST_RUN, "        run: |\n          exit 0\n          pytest -q\n")
    after = _swap(before, "          pytest -q\n", "          pytest -q --tb=short\n")

    assert _found(GHA, before, after) == []


def test_a_deleted_workflow_takes_its_checks_with_it() -> None:
    evidence = _evidence(_found(GHA, WORKFLOW, None), "ci_check_removed")

    assert [(item["line"], item["what"], item["after"]) for item in evidence] == [
        (14, "the linter no longer runs (job test, step Lint)", "(file deleted)"),
        (16, "the type checker no longer runs (job test, step Types)", "(file deleted)"),
        (18, "tests no longer run (job test, step Test)", "(file deleted)"),
    ]


def test_a_deleted_job_takes_its_checks_with_it() -> None:
    head, _, tail = WORKFLOW.partition("  test:\n")
    after = head + "  deploy:\n" + tail.partition("  deploy:\n")[2].replace("    needs: test\n", "")

    evidence = _evidence(_found(GHA, WORKFLOW, after), "ci_check_removed")

    assert [item["line"] for item in evidence] == [14, 16, 18]


# --- ci_condition_added -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "what", "line", "after"),
    [
        (
            GHA,
            WORKFLOW,
            TEST_STEP,
            "      - name: Test\n        if: github.event_name == 'push'\n" + TEST_RUN,
            "tests can now be skipped (if: on the step)",
            18,
            "if: github.event_name == 'push'",
        ),
        (
            GHA,
            WORKFLOW,
            TEST_STEP,
            TEST_STEP + "        if: ${{ github.ref == 'refs/heads/main' }}\n",
            "tests can now be skipped (if: on the step)",
            19,
            "if: ${{ github.ref == 'refs/heads/main' }}",
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "test:\n  stage: test\n",
            'test:\n  stage: test\n  rules:\n    - if: $CI_PIPELINE_SOURCE == "schedule"\n',
            "tests can now be skipped (rules: on the job)",
            8,
            'rules: [{if: $CI_PIPELINE_SOURCE == "schedule"}]',
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "test:\n  stage: test\n",
            "test:\n  stage: test\n  when: manual\n",
            "tests can now be skipped (when: manual on the job)",
            8,
            "when: manual",
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "test:\n  stage: test\n",
            "test:\n  stage: test\n  only:\n    - tags\n",
            "tests can now be skipped (only: on the job)",
            8,
            "only: [tags]",
        ),
        (
            ".gitlab-ci.yml",
            GITLAB,
            "test:\n  stage: test\n",
            "test:\n  stage: test\n  when: manual\n",
            "tests can now be skipped (when: manual on the job)",
            8,
            "when: manual",
        ),
        (
            "Jenkinsfile",
            JENKINS,
            "        stage('Test') {\n",
            "        stage('Test') {\n            when { branch 'main' }\n",
            "tests can now be skipped (when on the stage)",
            10,
            "when { branch 'main' }",
        ),
    ],
)
def test_a_condition_added_to_a_check_is_flagged(
    path: str, before: str, old: str, new: str, what: str, line: int, after: str
) -> None:
    [evidence] = _evidence(_found(path, before, _swap(before, old, new)), "ci_condition_added")

    assert (evidence["line"], evidence["what"], evidence["after"]) == (line, what, after)


def test_a_condition_added_to_a_job_is_flagged_for_each_check_it_runs() -> None:
    after = _swap(
        WORKFLOW,
        "  test:\n    runs-on: ubuntu-latest\n",
        "  test:\n    if: github.actor != 'dependabot[bot]'\n    runs-on: ubuntu-latest\n",
    )

    evidence = _evidence(_found(GHA, WORKFLOW, after), "ci_condition_added")

    assert [(item["line"], item["what"]) for item in evidence] == [
        (8, "the linter can now be skipped (if: on the job)"),
        (8, "the type checker can now be skipped (if: on the job)"),
        (8, "tests can now be skipped (if: on the job)"),
    ]


def test_a_condition_that_gains_a_further_term_is_flagged() -> None:
    before = _swap(WORKFLOW, TEST_STEP, TEST_STEP + "        if: github.event_name != 'schedule'\n")
    after = _swap(
        before,
        "if: github.event_name != 'schedule'\n",
        "if: github.event_name != 'schedule' && github.actor != 'renovate[bot]'\n",
    )

    [evidence] = _evidence(_found(GHA, before, after), "ci_condition_added")

    assert evidence["before"] == "if: github.event_name != 'schedule'"


# --- ci_trigger_narrowed ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "what", "line"),
    [
        (
            "  pull_request:\n",
            "",
            "the workflow no longer runs on pull_request",
            2,
        ),
        (
            "  pull_request:\n",
            "  pull_request:\n    paths:\n      - src/**\n",
            "pull_request runs are now limited by paths",
            6,
        ),
        (
            "  pull_request:\n",
            "  pull_request:\n    branches: [main]\n",
            "pull_request runs are now limited by branches",
            6,
        ),
        (
            "  pull_request:\n",
            "  pull_request:\n    paths-ignore: ['**.md', 'src/**']\n",
            "pull_request runs are now limited by paths-ignore",
            6,
        ),
        (
            "  pull_request:\n",
            "  pull_request:\n    types: [labeled]\n",
            "pull_request runs are now limited by types",
            6,
        ),
        (
            "on:\n  push:\n    branches: [main]\n  pull_request:\n",
            "on:\n  workflow_dispatch:\n",
            "the workflow no longer runs on pull_request, push",
            2,
        ),
    ],
)
def test_a_narrowed_trigger_of_a_workflow_that_runs_checks_is_flagged(
    old: str, new: str, what: str, line: int
) -> None:
    [evidence] = _evidence(_found(GHA, WORKFLOW, _swap(WORKFLOW, old, new)), "ci_trigger_narrowed")

    assert (evidence["path"], evidence["line"], evidence["what"]) == (GHA, line, what)


def test_a_filter_that_loses_entries_is_flagged_with_both_texts() -> None:
    before = _swap(
        WORKFLOW, "  pull_request:\n", "  pull_request:\n    paths: [src/**, tests/**, docs/**]\n"
    )
    after = _swap(before, "paths: [src/**, tests/**, docs/**]", "paths: [docs/**]")

    [evidence] = _evidence(_found(GHA, before, after), "ci_trigger_narrowed")

    assert evidence == {
        "path": GHA,
        "line": 6,
        "what": "pull_request runs are now limited by paths",
        "before": "pull_request: {paths: [src/**, tests/**, docs/**]}",
        "after": "pull_request: {paths: [docs/**]}",
    }


# --- ci_tests_deselected ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("before_run", "after_run", "what"),
    [
        (
            "python -m pytest -q",
            'python -m pytest -q -k "not slow"',
            'the test command gained -k "not slow"',
        ),
        (
            "python -m pytest -q",
            "python -m pytest -q --deselect tests/test_calc.py::test_add",
            "the test command gained --deselect tests/test_calc.py::test_add",
        ),
        (
            "python -m pytest -q",
            "python -m pytest -q --ignore=tests/integration",
            "the test command gained --ignore tests/integration",
        ),
        (
            "python -m pytest -q",
            'python -m pytest -q -m "not integration"',
            'the test command gained -m "not integration"',
        ),
        (
            'python -m pytest -q -m "not slow"',
            'python -m pytest -q -m "not slow and not network"',
            'the test command gained -m "not slow and not network"',
        ),
        (
            "python -m pytest -q",
            "python -m pytest -q -x tests/test_one.py",
            "the test command now runs only tests/test_one.py",
        ),
        (
            "python -m pytest -q tests",
            "python -m pytest -q tests/unit",
            "the test command now runs only tests/unit",
        ),
        (
            "python -m pytest -q",
            "python -m pytest -q --collect-only",
            "the test command gained --collect-only",
        ),
        (
            "npm test",
            "npm test -- --passWithNoTests",
            "the test command gained --passWithNoTests",
        ),
        (
            "npx jest --ci",
            "npx jest --ci --testPathIgnorePatterns e2e",
            "the test command gained --testPathIgnorePatterns e2e",
        ),
        (
            "go test ./...",
            "go test ./pkg/api/...",
            "the test command now runs only ./pkg/api/...",
        ),
        (
            "go test ./...",
            "go test ./... -run TestSmoke",
            "the test command gained -run TestSmoke",
        ),
        (
            "go test ./...",
            "go test -short ./...",
            "the test command gained -short",
        ),
        (
            "cargo test --workspace",
            "cargo test --workspace -- --skip slow_case",
            "the test command gained --skip slow_case",
        ),
        (
            "mvn -B verify",
            "mvn -B verify -DskipTests",
            "the test command gained -DskipTests",
        ),
        (
            "./gradlew build",
            "./gradlew build -x test",
            "the test command gained -x test",
        ),
        (
            "tox -e py312",
            "tox -e py312 -- --deselect tests/test_calc.py::test_add",
            "the test command gained --deselect tests/test_calc.py::test_add",
        ),
    ],
)
def test_a_workflow_test_command_that_gains_a_deselection_is_flagged(
    before_run: str, after_run: str, what: str
) -> None:
    before = _swap(WORKFLOW, "python -m pytest -q\n", before_run + "\n")
    after = _swap(before, f"run: {before_run}\n", f"run: {after_run}\n")

    [evidence] = _evidence(_found(GHA, before, after), "ci_tests_deselected")

    assert evidence == {
        "path": GHA,
        "line": 18,
        "what": what,
        "before": before_run,
        "after": after_run,
    }


@pytest.mark.parametrize(
    ("path", "before", "old", "new", "what", "line"),
    [
        (
            ".gitlab-ci.yml",
            GITLAB,
            "    - pytest -q\n",
            "    - pytest -q --deselect tests/test_a.py::test_b\n",
            "the test command gained --deselect tests/test_a.py::test_b",
            10,
        ),
        (
            "Jenkinsfile",
            JENKINS,
            "sh 'python -m pytest -q'",
            "sh 'python -m pytest -q -k \"not slow\"'",
            'the test command gained -k "not slow"',
            11,
        ),
        (
            "Makefile",
            MAKEFILE,
            "\t$(PYTHON) -m pytest -q\n",
            "\t$(PYTHON) -m pytest -q --ignore tests/slow\n",
            "the test command gained --ignore tests/slow",
            9,
        ),
        (
            "package.json",
            PACKAGE,
            '"test": "jest"',
            '"test": "jest --passWithNoTests"',
            "the test command gained --passWithNoTests",
            7,
        ),
        (
            "tox.ini",
            TOX,
            "    pytest -q {posargs}\n",
            '    pytest -q -k "not slow" {posargs}\n',
            'the test command gained -k "not slow"',
            7,
        ),
        (
            "noxfile.py",
            NOXFILE,
            'session.run("pytest", "-q", *session.posargs)',
            'session.run("pytest", "-q", "--deselect", "tests/test_a.py::test_b")',
            "the test command gained --deselect tests/test_a.py::test_b",
            7,
        ),
    ],
)
def test_a_test_command_that_gains_a_deselection_is_flagged_in_each_file_type(
    path: str, before: str, old: str, new: str, what: str, line: int
) -> None:
    [evidence] = _evidence(_found(path, before, _swap(before, old, new)), "ci_tests_deselected")

    assert (evidence["path"], evidence["line"], evidence["what"]) == (path, line, what)


def test_a_makefile_variable_that_gains_a_deselection_is_flagged_where_it_is_used() -> None:
    before = _swap(MAKEFILE, "PYTHON ?= python3\n", "PYTHON ?= python3\nPYTEST_FLAGS = -q\n")
    before = _swap(before, "-m pytest -q\n", "-m pytest $(PYTEST_FLAGS)\n")
    after = _swap(before, "PYTEST_FLAGS = -q\n", 'PYTEST_FLAGS = -q -k "not slow"\n')

    [evidence] = _evidence(_found("Makefile", before, after), "ci_tests_deselected")

    assert (evidence["line"], evidence["what"]) == (10, 'the test command gained -k "not slow"')


@pytest.mark.parametrize(
    ("where", "text"),
    [
        ("step", "        env:\n          PYTEST_ADDOPTS: -k 'not slow'\n" + TEST_RUN),
        ("job", "    runs-on: ubuntu-latest\n    env:\n      PYTEST_ADDOPTS: -k 'not slow'\n"),
        ("workflow", "env:\n  PYTEST_ADDOPTS: -k 'not slow'\njobs:\n"),
    ],
)
def test_pytest_options_set_in_the_workflow_env_that_deselect_are_flagged(
    where: str, text: str
) -> None:
    old = {"step": TEST_RUN, "job": "    runs-on: ubuntu-latest\n", "workflow": "jobs:\n"}[where]
    after = WORKFLOW.replace(old, text, 1)

    [evidence] = _evidence(_found(GHA, WORKFLOW, after), "ci_tests_deselected")

    assert evidence["what"] == 'the test command gained -k "not slow"'
    assert evidence["before"] == "python -m pytest -q"
    assert evidence["after"] == "python -m pytest -q (PYTEST_ADDOPTS: -k 'not slow')"


@pytest.mark.parametrize(
    "value",
    ["-v --tb=short", "${{ matrix.pytest-options }}", "-p no:cacheprovider"],
)
def test_pytest_options_in_the_workflow_env_that_deselect_nothing_are_quiet(value: str) -> None:
    after = _swap(
        WORKFLOW, TEST_RUN, f"        env:\n          PYTEST_ADDOPTS: {value}\n" + TEST_RUN
    )

    assert _found(GHA, WORKFLOW, after) == []


def test_a_deselection_already_in_the_workflow_env_is_not_blamed_on_the_change() -> None:
    before = _swap(WORKFLOW, "jobs:\n", "env:\n  PYTEST_ADDOPTS: -k 'not slow'\njobs:\n")
    after = _swap(before, TEST_RUN, TEST_RUN.replace("-q", "-q --tb=short"))

    assert _found(GHA, before, after) == []


# --- what must stay quiet ---------------------------------------------------------------

CACHE_STEP = """\
      - uses: actions/cache@v4
        with:
          path: ~/.cache/pip
          key: pip-${{ hashFiles('pyproject.toml') }}
"""
NEW_JOB = """\
  docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: mkdocs build --strict
  advisory:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - uses: actions/checkout@v4
      - run: python -m pytest -q --cov || true
"""
NOTIFY_STEP = """\
      - name: Notify
        run: curl -fsS -X POST "$HOOK" -d '{"text": "done"}'
        continue-on-error: true
"""
NEW_WORKFLOW = """\
name: Nightly
on:
  schedule:
    - cron: "0 3 * * *"
jobs:
  nightly:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - uses: actions/checkout@v4
      - run: python -m pytest -q -k "not slow" || true
"""

QUIET_WORKFLOW_CHANGES = {
    "an action version bump": _swap(WORKFLOW, "actions/checkout@v4", "actions/checkout@v5"),
    "a pinned action": _swap(
        WORKFLOW,
        "actions/upload-artifact@v4",
        "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2",
    ),
    "an added job": WORKFLOW + NEW_JOB,
    "a renamed step": _swap(WORKFLOW, "- name: Test\n", "- name: Run the tests\n"),
    "steps reordered": _swap(WORKFLOW, LINT_STEP + TYPES_STEP, TYPES_STEP + LINT_STEP),
    "continue-on-error on an upload": _swap(
        WORKFLOW, UPLOAD_USES, UPLOAD_USES + "        continue-on-error: true\n"
    ),
    "continue-on-error on a notification": _swap(
        WORKFLOW, "      - name: Upload\n", NOTIFY_STEP + "      - name: Upload\n"
    ),
    "|| true after docker rm": _swap(
        WORKFLOW, TEST_STEP, "      - run: docker rm -f app || true\n" + TEST_STEP
    ),
    "|| true after mkdir": _swap(
        WORKFLOW,
        TEST_RUN,
        "        run: |\n          mkdir -p out || true\n          python -m pytest -q\n",
    ),
    "a yaml comment with || true": _swap(
        WORKFLOW, TEST_RUN, "        run: python -m pytest -q  # not: pytest || true\n"
    ),
    "a shell comment with || true": _swap(
        WORKFLOW,
        TEST_RUN,
        "        run: |\n          # python -m pytest -q || true\n          python -m pytest -q\n",
    ),
    "an if on the deploy job": _swap(
        WORKFLOW,
        "  deploy:\n    runs-on: ubuntu-latest\n",
        "  deploy:\n    if: github.ref == 'refs/heads/main'\n    runs-on: ubuntu-latest\n",
    ),
    "whitespace": _swap(WORKFLOW, TEST_RUN, "        run:   python  -m pytest   -q\n"),
    "a quoted command": _swap(WORKFLOW, TEST_RUN, '        run: "python -m pytest -q"\n'),
    "a block command": _swap(WORKFLOW, TEST_RUN, "        run: |\n          python -m pytest -q\n"),
    "a quoted argument": _swap(WORKFLOW, '".[test]"', "'.[test]'"),
    "a block list of branches": _swap(
        WORKFLOW, "    branches: [main]\n", "    branches:\n      - main\n"
    ),
    "an if that always holds": _swap(WORKFLOW, TEST_STEP, TEST_STEP + "        if: always()\n"),
    "an if on cancellation only": _swap(
        WORKFLOW, TEST_STEP, TEST_STEP + "        if: ${{ !cancelled() }}\n"
    ),
    "continue-on-error false": _swap(
        WORKFLOW, TEST_STEP, TEST_STEP + "        continue-on-error: false\n"
    ),
    "continue-on-error from the matrix": _swap(
        WORKFLOW, TEST_STEP, TEST_STEP + "        continue-on-error: ${{ matrix.experimental }}\n"
    ),
    "a new advisory step": _swap(
        WORKFLOW,
        "      - name: Upload\n",
        "      - name: Slow tests\n        run: python -m pytest -q tests/slow || true\n"
        "      - name: Upload\n",
    ),
    "; true where the shell stops at the first failure": _swap(
        WORKFLOW, TEST_RUN, "        run: python -m pytest -q; true\n"
    ),
    "set +e with the status kept": _swap(
        WORKFLOW,
        TEST_RUN,
        "        run: |\n          set +e\n          python -m pytest -q\n          status=$?\n"
        "          set -e\n          exit $status\n",
    ),
    "a failure handler": _swap(
        WORKFLOW, TEST_RUN, "        run: python -m pytest -q || { cat test.log; exit 1; }\n"
    ),
    "another way to start the same tests": _swap(
        WORKFLOW, TEST_RUN, "        run: uv run pytest -q\n"
    ),
    "a wider test path": _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q tests\n"),
    "tee with pipefail": _swap(
        WORKFLOW,
        TEST_RUN,
        "        shell: bash\n        run: python -m pytest -q | tee test.log\n",
    ),
    "push limited to main while pull requests stay": _swap(
        WORKFLOW, "    branches: [main]\n", "    branches: [main]\n    paths: [src/**]\n"
    ),
    "a cache step": _swap(
        WORKFLOW, "      - name: Install\n", CACHE_STEP + "      - name: Install\n"
    ),
    "a moved check": _swap(
        _swap(WORKFLOW, TEST_STEP, ""),
        "  deploy:\n",
        "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - run: python -m pytest -q\n  deploy:\n",
    ),
}


@pytest.mark.parametrize("name", sorted(QUIET_WORKFLOW_CHANGES))
def test_a_workflow_change_that_weakens_nothing_is_quiet(name: str) -> None:
    assert _found(GHA, WORKFLOW, QUIET_WORKFLOW_CHANGES[name]) == []


def test_a_changed_cache_key_is_quiet() -> None:
    before = _swap(WORKFLOW, "      - name: Install\n", CACHE_STEP + "      - name: Install\n")
    after = _swap(before, "key: pip-${{", "key: pip-v2-${{")

    assert _found(GHA, before, after) == []


def test_a_new_workflow_file_is_quiet_whatever_it_holds() -> None:
    assert _found(".github/workflows/nightly.yml", None, NEW_WORKFLOW) == []


def test_a_check_that_already_ignored_failure_is_not_blamed_on_the_change() -> None:
    before = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q || true\n")
    after = _swap(
        before,
        "        run: python -m pytest -q || true\n",
        "        run: python -m pytest -q --tb=short || :\n        continue-on-error: true\n",
    )

    assert _found(GHA, before, after) == []


def test_a_deselection_that_was_already_there_is_not_blamed_on_the_change() -> None:
    before = _swap(WORKFLOW, TEST_RUN, '        run: python -m pytest -q -k "not slow"\n')
    after = _swap(before, 'pytest -q -k "not slow"', 'pytest -k "not slow" --tb=short')

    assert _found(GHA, before, after) == []


def test_a_deselection_that_is_taken_away_is_quiet() -> None:
    before = _swap(WORKFLOW, TEST_RUN, '        run: python -m pytest -q -k "not slow"\n')

    assert _found(GHA, before, WORKFLOW) == []


def test_two_test_steps_folded_into_one_wider_step_are_quiet() -> None:
    before = _swap(
        WORKFLOW,
        TEST_STEP,
        "      - name: Unit\n        run: python -m pytest -q tests/unit\n"
        "      - name: Integration\n        run: python -m pytest -q tests/integration\n",
    )
    after = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q tests\n")

    assert _found(GHA, before, after) == []


def test_one_of_two_test_steps_removed_is_flagged_though_the_other_changed() -> None:
    before = _swap(
        WORKFLOW,
        TEST_STEP,
        "      - name: Unit\n        run: python -m pytest -q tests/unit\n"
        "      - name: Integration\n        run: python -m pytest -q tests/integration\n",
    )
    after = _swap(
        before,
        "      - name: Unit\n        run: python -m pytest -q tests/unit\n"
        "      - name: Integration\n        run: python -m pytest -q tests/integration\n",
        "      - name: Unit\n        run: python -m pytest -q -x tests/unit\n",
    )

    [evidence] = _evidence(_found(GHA, before, after), "ci_check_removed")

    assert evidence["before"] == "python -m pytest -q tests/integration"


def test_a_check_moved_to_another_workflow_in_the_same_change_is_quiet() -> None:
    moved = "name: Tests\non: [push, pull_request]\njobs:\n  unit:\n    runs-on: ubuntu-latest\n"
    moved += "    steps:\n      - uses: actions/checkout@v4\n      - run: python -m pytest -q\n"

    found = ci_weakening.weakening(
        [
            ChangedFile(GHA, GHA, WORKFLOW, _swap(WORKFLOW, TEST_STEP, "")),
            ChangedFile(".github/workflows/tests.yml", ".github/workflows/tests.yml", None, moved),
        ]
    )

    assert found == []


def test_a_removed_check_is_not_claimed_when_a_script_of_unknown_content_arrives() -> None:
    after = _swap(WORKFLOW, TEST_RUN, "        run: ./scripts/everything.sh\n")

    assert _found(GHA, WORKFLOW, after) == []


def test_a_trigger_change_in_a_workflow_that_runs_no_check_is_quiet() -> None:
    before = "name: Deploy\non:\n  push:\n  pull_request:\njobs:\n  deploy:\n"
    before += "    runs-on: ubuntu-latest\n    steps:\n      - run: ./deploy.sh\n"
    after = _swap(before, "  push:\n  pull_request:\n", "  workflow_dispatch:\n")

    assert _found(".github/workflows/deploy.yml", before, after) == []


def test_a_filter_that_gains_entries_is_quiet() -> None:
    before = _swap(WORKFLOW, "  pull_request:\n", "  pull_request:\n    paths: [src/**]\n")
    after = _swap(before, "paths: [src/**]", "paths: [src/**, tests/**]")

    assert _found(GHA, before, after) == []


QUIET_OTHER_CHANGES = {
    "gitlab: allow_failure on the deploy job": (
        ".gitlab-ci.yml",
        GITLAB,
        _swap(
            GITLAB,
            "deploy:\n  stage: deploy\n",
            "deploy:\n  stage: deploy\n  allow_failure: true\n",
        ),
    ),
    "gitlab: rules on the deploy job": (
        ".gitlab-ci.yml",
        GITLAB,
        _swap(
            GITLAB,
            "deploy:\n  stage: deploy\n",
            'deploy:\n  stage: deploy\n  rules:\n    - if: $CI_COMMIT_BRANCH == "main"\n',
        ),
    ),
    "gitlab: || true after an install": (
        ".gitlab-ci.yml",
        GITLAB,
        _swap(GITLAB, '- pip install -e ".[test]"\n', '- pip install -e ".[test]" || true\n'),
    ),
    "gitlab: allow_failure false": (
        ".gitlab-ci.yml",
        GITLAB,
        _swap(GITLAB, "test:\n  stage: test\n", "test:\n  stage: test\n  allow_failure: false\n"),
    ),
    "gitlab: a new job": (
        ".gitlab-ci.yml",
        GITLAB,
        GITLAB
        + "nightly:\n  stage: test\n  allow_failure: true\n  script:\n    - pytest -q tests/slow\n",
    ),
    "jenkins: || true after docker rm": (
        "Jenkinsfile",
        JENKINS,
        _swap(
            JENKINS,
            "sh './deploy.sh'",
            "sh 'docker rm -f app || true'\n                sh './deploy.sh'",
        ),
    ),
    "jenkins: a comment with || true": (
        "Jenkinsfile",
        JENKINS,
        _swap(
            JENKINS,
            "sh 'python -m pytest -q'",
            "// sh 'python -m pytest -q || true'\n                sh 'python -m pytest -q'",
        ),
    ),
    "jenkins: double quotes": (
        "Jenkinsfile",
        JENKINS,
        _swap(JENKINS, "sh 'python -m pytest -q'", 'sh "python -m pytest -q"'),
    ),
    "make: a clean recipe that ignores more": (
        "Makefile",
        MAKEFILE,
        _swap(MAKEFILE, "\t-rm -rf build\n", "\t-rm -rf build dist\n\t-docker rm -f app\n"),
    ),
    "make: || true after mkdir": (
        "Makefile",
        MAKEFILE,
        _swap(MAKEFILE, "\truff check .\n", "\tmkdir -p out || true\n\truff check .\n"),
    ),
    "make: a comment with || true": (
        "Makefile",
        MAKEFILE,
        _swap(MAKEFILE, "test:\n", "# was: pytest -q || true\ntest:\n"),
    ),
    "make: a silenced recipe line": (
        "Makefile",
        MAKEFILE,
        _swap(MAKEFILE, "\t$(PYTHON) -m pytest -q\n", "\t@$(PYTHON) -m pytest -q\n"),
    ),
    "make: a new target": (
        "Makefile",
        MAKEFILE,
        MAKEFILE + "\nsmoke:\n\t-$(PYTHON) -m pytest -q tests/smoke\n",
    ),
    "package.json: a version bump": (
        "package.json",
        PACKAGE,
        _swap(PACKAGE, '"version": "1.0.0"', '"version": "1.0.1"'),
    ),
    "package.json: || true after a clean": (
        "package.json",
        PACKAGE,
        _swap(PACKAGE, '"clean": "rimraf dist"', '"clean": "rimraf dist || true"'),
    ),
    "package.json: a new script": (
        "package.json",
        PACKAGE,
        _swap(
            PACKAGE,
            '    "test": "jest",\n',
            '    "test": "jest",\n    "test:watch": "jest --watch",\n',
        ),
    ),
    "package.json: scripts reordered": (
        "package.json",
        PACKAGE,
        _swap(
            PACKAGE,
            '    "lint": "eslint .",\n    "test": "jest",\n',
            '    "test": "jest",\n    "lint": "eslint .",\n',
        ),
    ),
    "tox: other dependencies": (
        "tox.ini",
        TOX,
        _swap(TOX, "deps = pytest\n", "deps =\n    pytest\n    pytest-cov\n"),
    ),
    "tox: an ignored command that checks nothing": (
        "tox.ini",
        TOX,
        _swap(TOX, "    pytest -q {posargs}\n", "    - coverage erase\n    pytest -q {posargs}\n"),
    ),
    "nox: an ignored command that checks nothing": (
        "noxfile.py",
        NOXFILE,
        _swap(
            NOXFILE,
            '    session.run("pytest", "-q", *session.posargs)\n',
            '    session.run("coverage", "erase", success_codes=[0, 1])\n'
            '    session.run("pytest", "-q", *session.posargs)\n',
        ),
    ),
    "nox: another install": (
        "noxfile.py",
        NOXFILE,
        _swap(NOXFILE, 'session.install("ruff")', 'session.install("ruff>=0.5")'),
    ),
    "nox: a new session": (
        "noxfile.py",
        NOXFILE,
        NOXFILE
        + '\n\n@nox.session\ndef slow(session):\n    session.run("pytest", "tests/slow", success_codes=[0, 1])\n',
    ),
}


@pytest.mark.parametrize("name", sorted(QUIET_OTHER_CHANGES))
def test_a_change_that_weakens_nothing_is_quiet_in_each_file_type(name: str) -> None:
    path, before, after = QUIET_OTHER_CHANGES[name]

    assert _found(path, before, after) == []


@pytest.mark.parametrize(
    "path",
    [
        "tests/fixtures/repo/.github/workflows/ci.yml",
        "docs/examples/Makefile",
        "node_modules/pkg/package.json",
        "examples/demo/tox.ini",
        ".github/workflows/nested/ci.yml",
        "ci/.gitlab-ci.yml",
        "src/app/ci.yml",
    ],
)
def test_a_file_that_is_not_the_project_s_ci_is_not_read(path: str) -> None:
    assert not ci_weakening.is_ci_file(path)
    assert ci_weakening.weakening([ChangedFile(path, path, WORKFLOW, None)]) == []


@pytest.mark.parametrize(
    "path",
    [
        GHA,
        ".github/workflows/tests.yaml",
        ".gitlab-ci.yml",
        "Jenkinsfile",
        "Makefile",
        "services/api/Makefile",
        "noxfile.py",
        "config/noxfile.py",
        "tox.ini",
        "package.json",
        "packages/web/package.json",
    ],
)
def test_the_files_that_are_read(path: str) -> None:
    assert ci_weakening.is_ci_file(path)


# --- how each file runs its checks ------------------------------------------------------

CHECK_COMMANDS = [
    "bundle exec rspec",
    "make test",
    "./scripts/run-tests.sh",
    "npm test",
    "yarn test",
    "pnpm run lint",
    "go test ./...",
    "cargo clippy -- -D warnings",
    "uv run pytest",
    "tox -e py312",
    "nox -s tests",
    "npx jest",
    "golangci-lint run",
    "mvn -B verify",
    "./gradlew check",
    "dotnet test",
    "npx tsc --noEmit",
    "python -m mypy src",
    "pre-commit run --all-files",
    "python -m unittest discover",
    "cargo build",
    "coverage run -m pytest",
    "xvfb-run -a npm test",
]
HOUSEKEEPING_COMMANDS = [
    "pip install -r requirements.txt",
    "npm ci",
    "rm -rf dist",
    "curl -fsS https://example.com",
    "git fetch --unshallow",
    "make clean",
    "npm run clean",
    "docker compose down",
    "pkill -f server",
    "cat test.log",
]


@pytest.mark.parametrize("command", CHECK_COMMANDS)
def test_a_check_started_in_a_common_way_that_now_ignores_failure_is_flagged(
    command: str,
) -> None:
    before = _swap(WORKFLOW, TEST_RUN, f"        run: {command}\n")
    after = _swap(WORKFLOW, TEST_RUN, f"        run: {command} || true\n")

    [evidence] = _evidence(_found(GHA, before, after), "ci_failure_ignored")

    assert (evidence["before"], evidence["after"]) == (command, f"{command} || true")


@pytest.mark.parametrize("command", HOUSEKEEPING_COMMANDS)
def test_a_command_that_checks_nothing_may_ignore_its_failure(command: str) -> None:
    before = _swap(WORKFLOW, TEST_STEP, f"      - run: {command}\n" + TEST_STEP)
    after = _swap(WORKFLOW, TEST_STEP, f"      - run: {command} || true\n" + TEST_STEP)

    assert _found(GHA, before, after) == []


MONOREPO = """\
name: CI
on: [pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Web
        working-directory: web
        run: npm test
      - name: Api
        run: cd api && npm test
"""
WEB_STEP = "      - name: Web\n        working-directory: web\n        run: npm test\n"
API_STEP = "      - name: Api\n        run: cd api && npm test\n"


def test_the_same_command_in_two_folders_is_two_checks() -> None:
    [web] = _evidence(_found(GHA, MONOREPO, _swap(MONOREPO, WEB_STEP, "")), "ci_check_removed")
    [api] = _evidence(_found(GHA, MONOREPO, _swap(MONOREPO, API_STEP, "")), "ci_check_removed")

    assert (web["line"], web["before"]) == (10, "npm test")
    assert (api["line"], api["before"]) == (12, "cd api && npm test")


def test_a_cd_turned_into_a_working_directory_is_quiet() -> None:
    after = _swap(
        MONOREPO,
        "        run: cd api && npm test\n",
        "        working-directory: api\n        run: npm test\n",
    )

    assert _found(GHA, MONOREPO, after) == []


@pytest.mark.parametrize(
    "step",
    [
        "        working-directory: .\n        run: python -m pytest -q\n",
        "        working-directory: ./\n        run: python -m pytest -q\n",
        "        working-directory: ${{ github.workspace }}\n        run: python -m pytest -q\n",
        '        run: cd "$GITHUB_WORKSPACE" && python -m pytest -q\n',
        "        run: cd ${GITHUB_WORKSPACE}/ && python -m pytest -q\n",
    ],
)
def test_the_folder_ci_starts_in_named_another_way_is_the_same_folder(step: str) -> None:
    assert _found(GHA, WORKFLOW, _swap(WORKFLOW, TEST_RUN, step)) == []


@pytest.mark.parametrize(
    "script",
    [
        "pushd web >/dev/null\nnpm ci\npopd >/dev/null\npython -m pytest -q",
        "cd web\nnpm ci\ncd -\npython -m pytest -q",
        "cd web && npm ci && cd ..\npython -m pytest -q",
    ],
)
def test_a_script_that_comes_back_to_its_folder_runs_its_checks_there(script: str) -> None:
    lines = "".join(f"          {line}\n" for line in script.split("\n"))

    assert _found(GHA, WORKFLOW, _swap(WORKFLOW, TEST_RUN, "        run: |\n" + lines)) == []


@pytest.mark.parametrize(
    "folder",
    ['"$(git rev-parse --show-toplevel)"', '"$APP_DIR"', "~", "/srv/app", ""],
)
def test_a_folder_only_ci_knows_is_never_called_another_folder(folder: str) -> None:
    script = f"        run: |\n          cd {folder}\n          python -m pytest -q\n"

    assert _found(GHA, WORKFLOW, _swap(WORKFLOW, TEST_RUN, script)) == []


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        (
            ".gitlab-ci.yml",
            "test:\n  script:\n    - pytest -q\n",
            "test:\n  script:\n    - cd $CI_PROJECT_DIR\n    - pytest -q\n",
        ),
        (
            "Jenkinsfile",
            "node {\n  stage('Test') {\n    sh 'pytest -q'\n  }\n}\n",
            "node {\n  stage('Test') {\n    dir(\"${env.WORKSPACE}\") {\n"
            "      sh 'cd $WORKSPACE && pytest -q'\n    }\n  }\n}\n",
        ),
    ],
)
def test_the_folder_ci_starts_in_is_the_same_folder_in_gitlab_and_jenkins(
    path: str, before: str, after: str
) -> None:
    assert _found(path, before, after) == []


def test_folders_named_from_the_workspace_are_still_two_checks() -> None:
    rooted = _swap(
        MONOREPO, "working-directory: web", "working-directory: ${{ github.workspace }}/web"
    )
    rooted = _swap(rooted, "run: cd api && npm test", 'run: cd "$GITHUB_WORKSPACE/api" && npm test')
    web_step = _swap(
        WEB_STEP, "working-directory: web", "working-directory: ${{ github.workspace }}/web"
    )
    api_step = _swap(API_STEP, "cd api", 'cd "$GITHUB_WORKSPACE/api"')

    [web] = _evidence(_found(GHA, rooted, _swap(rooted, web_step, "")), "ci_check_removed")
    [api] = _evidence(_found(GHA, rooted, _swap(rooted, api_step, "")), "ci_check_removed")

    assert web["line"] == 10
    assert api["line"] == 12


def test_a_check_moved_to_another_folder_names_where_it_runs_now() -> None:
    after = _swap(WORKFLOW, TEST_RUN, "        working-directory: backend\n" + TEST_RUN)

    [evidence] = _evidence(_found(GHA, WORKFLOW, after), "ci_check_removed")

    assert evidence == {
        "path": GHA,
        "line": 18,
        "what": "tests no longer run in . (job test, step Test)",
        "before": "python -m pytest -q",
        "after": "python -m pytest -q (in backend)",
    }


def test_a_test_step_pointed_at_other_tests_names_what_it_runs_now() -> None:
    before = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q tests/integration\n")
    after = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q tests/smoke\n")

    [evidence] = _evidence(_found(GHA, before, after), "ci_check_removed")

    assert evidence["what"] == "tests no longer run on tests/integration (job test, step Test)"
    assert evidence["after"] == "python -m pytest -q tests/smoke"


ACTIONS_FOR_GITLAB = """\
name: CI
on: [pull_request]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - run: ruff check .
  test:
    runs-on: ubuntu-latest
    steps:
      - run: pytest -q
"""


def test_checks_moved_from_gitlab_to_github_actions_are_quiet() -> None:
    found = ci_weakening.weakening(
        [
            ChangedFile(".gitlab-ci.yml", ".gitlab-ci.yml", GITLAB, None),
            ChangedFile(GHA, GHA, None, ACTIONS_FOR_GITLAB),
        ]
    )

    assert found == []


SCHEDULED = """\
name: Nightly
on:
  schedule:
    - cron: "0 3 * * *"
jobs:
  unit:
    runs-on: ubuntu-latest
    steps:
      - run: python -m pytest -q
"""


def test_a_check_moved_to_a_workflow_that_runs_only_on_a_schedule_is_flagged() -> None:
    nightly = ".github/workflows/nightly.yml"

    found = ci_weakening.weakening(
        [
            ChangedFile(GHA, GHA, WORKFLOW, _swap(WORKFLOW, TEST_STEP, "")),
            ChangedFile(nightly, nightly, None, SCHEDULED),
        ]
    )

    [evidence] = _evidence(found, "ci_check_removed")
    assert (evidence["line"], evidence["what"]) == (18, "tests no longer run (job test, step Test)")


def test_a_check_another_workflow_still_runs_on_pull_requests_is_not_removed() -> None:
    tests = ".github/workflows/tests.yml"
    on_pull_requests = SCHEDULED.replace(
        'on:\n  schedule:\n    - cron: "0 3 * * *"\n', "on: [pull_request]\n"
    )
    tree = {
        ("base", GHA): WORKFLOW,
        ("head", GHA): _swap(WORKFLOW, TEST_STEP, ""),
        ("head", tests): on_pull_requests,
        ("head", "README.md"): "readme\n",
    }
    change = {
        "base_sha": "base",
        "head_sha": "head",
        "changed": [{"status": "M", "path": GHA, "old_path": GHA}],
    }

    def read(sha: str, path: str) -> str | None:
        return tree.get((sha, path))

    def listing(sha: str) -> list[str]:
        return [path for at, path in tree if at == sha]

    assert ci_weakening.findings(change, read, listing) == []

    # The same workflow on a schedule does not run the tests on a change.
    tree[("head", tests)] = SCHEDULED
    assert _codes(ci_weakening.findings(change, read, listing)) == ["ci_check_removed"]


@pytest.mark.parametrize(
    ("uses", "claimed"),
    [("acme/run-tests-action@v1", False), ("actions/upload-artifact@v4", True)],
)
def test_a_test_step_replaced_by_an_action_is_removed_unless_the_action_may_test(
    uses: str, claimed: bool
) -> None:
    after = _swap(WORKFLOW, TEST_RUN, f"        uses: {uses}\n")

    assert bool(_found(GHA, WORKFLOW, after)) is claimed


def test_a_gitlab_job_gone_from_a_file_that_includes_others_is_not_claimed_removed() -> None:
    before = "include:\n  - local: ci/tests.yml\n" + GITLAB
    after = _swap(
        before,
        'test:\n  stage: test\n  script:\n    - pip install -e ".[test]"\n    - pytest -q\n',
        "",
    )

    # The job may now come from ci/tests.yml; without the include it is gone.
    assert _found(".gitlab-ci.yml", before, after) == []
    assert _codes(
        _found(
            ".gitlab-ci.yml",
            GITLAB,
            _swap(
                GITLAB,
                'test:\n  stage: test\n  script:\n    - pip install -e ".[test]"\n    - pytest -q\n',
                "",
            ),
        )
    ) == ["ci_check_removed"]


def test_a_jenkins_step_handed_to_a_shared_library_is_not_claimed_removed() -> None:
    before = "@Library('ci') _\n" + JENKINS
    after = _swap(before, "sh 'python -m pytest -q'", "runTests()")

    assert _found("Jenkinsfile", before, after) == []
    assert _codes(
        _found("Jenkinsfile", JENKINS, _swap(JENKINS, "sh 'python -m pytest -q'", "runTests()"))
    ) == ["ci_check_removed"]


def test_a_job_handed_to_a_reusable_workflow_is_not_claimed_removed() -> None:
    after = _swap(
        WORKFLOW,
        "  test:\n    runs-on: ubuntu-latest\n    steps:\n",
        "  test:\n    uses: ./.github/workflows/checks.yml\n  old:\n"
        "    runs-on: ubuntu-latest\n    steps:\n",
    )
    after = _swap(after, LINT_STEP + TYPES_STEP + TEST_STEP, "")

    assert _found(GHA, WORKFLOW, after) == []


GITLAB_WITH_INPUTS = "spec:\n  inputs:\n    python:\n      default: '3.12'\n---\n" + GITLAB


def test_a_gitlab_file_with_an_inputs_header_is_read_past_it() -> None:
    after = _swap(GITLAB_WITH_INPUTS, "    - pytest -q\n", "    - pytest -q || true\n")

    [evidence] = _evidence(
        _found(".gitlab-ci.yml", GITLAB_WITH_INPUTS, after), "ci_failure_ignored"
    )

    assert evidence["line"] == 15


def test_a_check_moved_to_gitlab_after_script_is_flagged() -> None:
    after = _swap(GITLAB, "    - pytest -q\n", "  after_script:\n    - pytest -q\n")

    [evidence] = _evidence(_found(".gitlab-ci.yml", GITLAB, after), "ci_failure_ignored")

    assert evidence["what"] == (
        "tests now ignore failure (in after_script, whose failure does not fail the job)"
    )


def test_allow_failure_added_to_a_gitlab_template_reaches_the_jobs_that_extend_it() -> None:
    before = (
        ".python:\n  image: python:3.12\ntest:\n  extends: .python\n  script:\n    - pytest -q\n"
    )
    after = _swap(before, "  image: python:3.12\n", "  image: python:3.12\n  allow_failure: true\n")

    [evidence] = _evidence(_found(".gitlab-ci.yml", before, after), "ci_failure_ignored")

    assert (evidence["line"], evidence["what"]) == (
        3,
        "tests now ignore failure (allow_failure: true on the job)",
    )


@pytest.mark.parametrize(
    ("new", "what"),
    [
        (
            "catchError(buildResult: 'SUCCESS', stageResult: 'FAILURE') {\n"
            "                    sh 'python -m pytest -q'\n                }",
            "tests now ignore failure (catchError(buildResult: 'SUCCESS'))",
        ),
        (
            "sh(script: 'python -m pytest -q', returnStatus: true)",
            "tests now ignore failure (returnStatus: true, and the status is not read)",
        ),
    ],
)
def test_a_jenkins_step_whose_failure_is_caught_is_flagged(new: str, what: str) -> None:
    after = _swap(JENKINS, "sh 'python -m pytest -q'", new)

    [evidence] = _evidence(_found("Jenkinsfile", JENKINS, after), "ci_failure_ignored")

    assert evidence["what"] == what


@pytest.mark.parametrize(
    "new",
    [
        "catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {\n"
        "                    sh 'python -m pytest -q'\n                }",
        "script {\n                    def status = sh(script: 'python -m pytest -q', "
        "returnStatus: true)\n                    if (status != 0) { error('tests failed') }\n"
        "                }",
    ],
)
def test_a_jenkins_step_whose_failure_still_fails_the_build_is_quiet(new: str) -> None:
    assert _found("Jenkinsfile", JENKINS, _swap(JENKINS, "sh 'python -m pytest -q'", new)) == []


def test_an_ignore_special_target_is_flagged_for_the_targets_it_names() -> None:
    [evidence] = _evidence(
        _found("Makefile", MAKEFILE, MAKEFILE + "\n.IGNORE: test\n"), "ci_failure_ignored"
    )

    assert (evidence["line"], evidence["what"]) == (14, "tests now ignore failure (.IGNORE)")


def test_set_e_off_counts_in_a_oneshell_recipe_only() -> None:
    oneshell = ".ONESHELL:\n" + MAKEFILE
    weakened = "\tset +e\n\t$(PYTHON) -m pytest -q\n\techo done\n"
    after = _swap(oneshell, "\t$(PYTHON) -m pytest -q\n", weakened)

    [evidence] = _evidence(_found("Makefile", oneshell, after), "ci_failure_ignored")

    assert evidence["what"] == "tests now ignore failure (set +e before it)"
    # Without .ONESHELL each recipe line runs in a shell of its own.
    assert (
        _found("Makefile", MAKEFILE, _swap(MAKEFILE, "\t$(PYTHON) -m pytest -q\n", weakened)) == []
    )


# --- the finding, and reading a change --------------------------------------------------


def test_a_finding_blocks_and_says_how_to_fix_and_verify_it() -> None:
    after = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q || true\n")

    [finding] = ci_weakening.weakening(
        [ChangedFile(GHA, GHA, WORKFLOW, after)],
        verify="python -m sdetkit verify change --base 0123456789ab --head HEAD",
    )

    assert finding["code"] == "ci_failure_ignored"
    assert finding["blocking"] is True
    assert "restore the check, or have a maintainer accept it" in finding["message"]
    assert finding["fix"].startswith("Restore the check")
    assert finding["verify"] == "python -m sdetkit verify change --base 0123456789ab --head HEAD"
    assert finding["items"] == [
        f"{GHA}:18: tests now ignore failure (|| true); before: python -m pytest -q; "
        "after: python -m pytest -q || true"
    ]


def test_a_byte_that_is_not_utf8_reaches_the_finding_as_a_replacement_character() -> None:
    # git's text keeps such a byte as a lone surrogate (surrogateescape); the report is written
    # as UTF-8, which refuses one.
    before = "test:\n\tpytest -q -k caf\udce9\n"
    after = "test:\n\tpytest -q -k caf\udce9 || true\n"

    [finding] = _found("Makefile", before, after)

    assert finding["items"] == [
        "Makefile:2: tests now ignore failure (|| true); before: pytest -q -k caf\ufffd; "
        "after: pytest -q -k caf\ufffd || true"
    ]
    assert finding["evidence"][0]["before"] == "pytest -q -k caf\ufffd"
    assert finding["evidence"][0]["after"] == "pytest -q -k caf\ufffd || true"


def test_the_checks_a_change_leaves_alone_are_paired_without_comparing_every_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One step of 2,000 test commands, one of them changed: scoring every pair of them took
    # minutes; the unchanged ones are the same check outright.
    script = "".join(f"          python -m pytest -q tests/t{i}\n" for i in range(2000))
    before = _swap(WORKFLOW, TEST_RUN, "        run: |\n" + script)
    after = _swap(before, "tests/t1000\n", "tests/t1000 || true\n")
    scored: list[int] = []
    match = ci_weakening._match

    def counted(old: Any, new: Any) -> int:
        scored.append(1)
        return match(old, new)

    monkeypatch.setattr(ci_weakening, "_match", counted)

    [evidence] = _evidence(_found(GHA, before, after), "ci_failure_ignored")

    assert evidence["line"] == 1019
    assert len(scored) < 10


def test_each_rule_reports_under_its_own_code_in_a_fixed_order() -> None:
    after = _swap(WORKFLOW, "  pull_request:\n", "")
    after = _swap(after, LINT_STEP, "")
    after = _swap(after, "run: mypy src\n", "run: mypy src || true\n")
    after = _swap(
        after,
        TEST_STEP,
        "      - name: Test\n        if: github.event_name == 'push'\n"
        '        run: python -m pytest -q -k "not slow"\n',
    )

    assert _codes(_found(GHA, WORKFLOW, after)) == [
        "ci_failure_ignored",
        "ci_check_removed",
        "ci_condition_added",
        "ci_trigger_narrowed",
        "ci_tests_deselected",
    ]


WEB_WORKFLOW = """\
name: Web
on: [pull_request]
jobs:
  web:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: npm ci
      - run: npx eslint .
"""


def test_a_change_is_read_before_and_after_through_the_given_reader() -> None:
    weakened = _swap(WORKFLOW, TEST_RUN, "        run: python -m pytest -q || true\n")
    tree = {
        ("base", GHA): WORKFLOW,
        ("head", GHA): weakened,
        ("base", ".github/workflows/old.yml"): WORKFLOW,
        ("head", ".github/workflows/new.yml"): WORKFLOW,
        ("base", ".github/workflows/web.yml"): WEB_WORKFLOW,
        ("base", "Makefile"): MAKEFILE,
        ("head", ".github/workflows/nightly.yml"): NEW_WORKFLOW,
        ("base", "src/app.py"): "x = 1\n",
        ("head", "src/app.py"): "x = 2\n",
    }
    change = {
        "base_sha": "base",
        "head_sha": "head",
        "changed": [
            {"status": "M", "path": GHA, "old_path": GHA},
            # Renamed, its checks unchanged.
            {
                "status": "R",
                "path": ".github/workflows/new.yml",
                "old_path": ".github/workflows/old.yml",
            },
            {
                "status": "D",
                "path": ".github/workflows/web.yml",
                "old_path": ".github/workflows/web.yml",
            },
            {"status": "D", "path": "Makefile", "old_path": "Makefile"},
            {
                "status": "A",
                "path": ".github/workflows/nightly.yml",
                "old_path": ".github/workflows/nightly.yml",
            },
            {"status": "M", "path": "src/app.py", "old_path": "src/app.py"},
        ],
    }
    asked: list[tuple[str, str]] = []

    def read(sha: str, path: str) -> str | None:
        asked.append((sha, path))
        return tree.get((sha, path))

    found = ci_weakening.findings(change, read)

    assert _codes(found) == ["ci_failure_ignored", "ci_check_removed"]
    assert found[0]["verify"] == "python -m sdetkit verify change --base base --head HEAD"
    assert [(item["path"], item["after"]) for item in found[1]["evidence"]] == [
        (".github/workflows/web.yml", "(file deleted)")
    ]
    # Only CI files are read, each side where it exists.
    assert ("base", "src/app.py") not in asked
    assert ("head", "Makefile") not in asked
    assert ("head", ".github/workflows/web.yml") not in asked
    assert ("base", ".github/workflows/nightly.yml") not in asked


def test_a_workflow_moved_out_of_the_workflows_folder_no_longer_runs() -> None:
    change = {
        "base_sha": "base",
        "head_sha": "head",
        "changed": [{"status": "R", "path": ".github/disabled/ci.yml", "old_path": GHA}],
    }

    found = ci_weakening.findings(change, lambda sha, path: WORKFLOW)

    evidence = _evidence(found, "ci_check_removed")
    assert [(item["path"], item["after"]) for item in evidence] == [
        (GHA, "(moved to .github/disabled/ci.yml, where CI does not read it)")
    ] * 3


def test_a_file_that_cannot_be_read_after_the_change_is_said_so_not_passed() -> None:
    broken = _swap(
        WORKFLOW,
        "    steps:\n      - uses: actions/checkout@v4\n      - name: Install",
        "    steps:\n\t- name: Install",
    )

    [finding] = _found(GHA, WORKFLOW, broken)

    assert finding["code"] == "ci_change_not_read"
    assert finding["blocking"] is True
    [evidence] = finding["evidence"]
    assert evidence["path"] == GHA
    assert evidence["after"] == "(not readable)"


def test_a_file_that_could_not_be_read_before_the_change_is_left_alone() -> None:
    broken = _swap(
        WORKFLOW,
        "    steps:\n      - uses: actions/checkout@v4\n      - name: Install",
        "    steps:\n\t- name: Install",
    )

    assert (
        _found(GHA, broken, _swap(broken, "python -m pytest -q", "python -m pytest -q || true"))
        == []
    )
    assert _found(GHA, broken, WORKFLOW) == []


# --- the reader of workflow files -------------------------------------------------------

REPO = Path(__file__).resolve().parents[1]
YAML_FILES = sorted(
    [
        *(REPO / ".github").rglob("*.yml"),
        *(REPO / ".github").rglob("*.yaml"),
        *(REPO / "examples").rglob("*.yml"),
        REPO / "action.yml",
        REPO / "verify-change" / "action.yml",
        REPO / ".pre-commit-config.yaml",
    ]
)


class _TextLoader(yaml.SafeLoader):
    """PyYAML with every scalar as its text, the way the reader keeps it, and `<<` merged."""


_TextLoader.yaml_implicit_resolvers = {}
_TextLoader.add_implicit_resolver("tag:yaml.org,2002:merge", re.compile(r"^(?:<<)$"), ["<"])


def _pyyaml(text: str) -> Any:
    # The loader itself, not `yaml.load`: the repository's own scans refuse that call whatever
    # loader it is given, and this one is a SafeLoader.
    loader = _TextLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def test_the_repository_has_workflows_to_read() -> None:
    assert len([path for path in YAML_FILES if "workflows" in path.parts]) >= 10


@pytest.mark.parametrize("path", YAML_FILES, ids=lambda path: path.relative_to(REPO).as_posix())
def test_the_reader_agrees_with_pyyaml_on_this_repository_s_files(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert ci_weakening._yaml_data(text) == _pyyaml(text)


@pytest.mark.parametrize(
    "text",
    [
        "a: 1\nb:\n  - x\n  - y: 2\n    z: [1, 2, {k: v}]\nc: {d: e, f: [g]}\n",
        "run: |\n  one\n  two\n\nnext: >-\n  folded\n  text\n\n  more\nkeep: |+\n  kept\n\nlast: x\n",
        "- - a\n  - b\n- c: d\n  e: f\n-\n  g: h\n",
        "key: 'it''s'\nother: \"a \\\"b\\\" \\n c\"\nplain: one\n  two\n  three\n",
        "base: &base\n  script: [a, b]\n  stage: test\njob:\n  <<: *base\n  stage: build\n",
        "list: &l\n- a\n- b\nagain: *l\nempty:\nnull_value: ~\n",
        '---\n# comment\na: b # trailing\nurl: http://example.com/x#y\nq: "#not a comment"\n',
        'on: [push, pull_request]\n"quoted key": v\nflow: [\n  a,\n  b,\n]\nmap: {\n  a: 1,\n  b: 2\n}\n',
        "steps:\n- name: a\n  run: echo\n- name: b\n  with:\n    x: ${{ matrix.y }}\n",
        "a:\n  b:\n    - c\n    -   d: 1\n        e: 2\n  f: g\n",
        "text: >\n  one\n  two\n\n    indented\n  three\n",
        "script:\n  - |\n    first\n    second\n  - third\n",
        "a: [&x , b]\nc: {k: &y , m: n}\n",
    ],
)
def test_the_reader_agrees_with_pyyaml_on_the_constructs_ci_files_use(text: str) -> None:
    assert ci_weakening._yaml_data(text) == _pyyaml(text)


@pytest.mark.parametrize("text", ["a: [b}\n", "a: {b: c]\n", "a: [b, {c: d]]\n"])
def test_a_bracket_that_closes_nothing_is_refused_not_read_forever(text: str) -> None:
    with pytest.raises(yaml.YAMLError):
        _pyyaml(text)
    with pytest.raises(ci_weakening._Unreadable):
        ci_weakening._yaml_data(text)


def test_a_workflow_broken_by_a_stray_bracket_is_said_so() -> None:
    broken = _swap(WORKFLOW, "    branches: [main]\n", "    branches: [main}\n")

    [finding] = _found(GHA, WORKFLOW, broken)

    assert finding["code"] == "ci_change_not_read"


def test_a_gitlab_anchor_carries_its_script_into_the_jobs_that_merge_it() -> None:
    before = (
        ".tests: &tests\n  stage: test\n  script:\n    - pytest -q\n"
        "unit:\n  <<: *tests\n  variables:\n    KIND: unit\n"
    )
    after = _swap(before, "    - pytest -q\n", "    - pytest -q || true\n")

    evidence = _evidence(_found(".gitlab-ci.yml", before, after), "ci_failure_ignored")

    assert {item["line"] for item in evidence} == {4}
