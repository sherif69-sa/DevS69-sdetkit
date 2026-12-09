"""`sdetkit advise` reads evidence, not keywords (Phase 0.6).

It printed SHIP with no log at all, and any log holding the word "keyerror", "thread" or
"clock" became a BLOCKER, even a log of a run that passed.
"""

from __future__ import annotations

from pathlib import Path

from sdetkit import investigate

PASSING_LOG_WITH_KEYERROR = """\
============================= test session starts ==============================
collected 3 items

tests/test_cache.py ...                                                  [100%]

------------------------------ Captured log call -------------------------------
WARNING  cache:cache.py:41 lookup missed, KeyError: 'session' handled; thread pool idle
============================== 3 passed in 0.12s ===============================
"""

FAILING_KEYERROR_LOG = """\
=================================== FAILURES ===================================
_________________________________ test_lookup __________________________________

    def test_lookup():
>       assert table["missing"] == 1
E       KeyError: 'missing'

tests/test_table.py:4: KeyError
=========================== short test summary info ============================
FAILED tests/test_table.py::test_lookup - KeyError: 'missing'
========================= 1 failed, 2 passed in 0.10s ==========================
"""

ENV_KEYERROR_LOG = """\
    def test_settings():
>       url = os.environ["DATABASE_URL"]
E       KeyError: 'DATABASE_URL'

tests/test_settings.py:6: KeyError
=========================== short test summary info ============================
FAILED tests/test_settings.py::test_settings - KeyError: 'DATABASE_URL'
============================== 1 failed in 0.05s ===============================
"""

PLAIN_TRACEBACK = """\
Traceback (most recent call last):
  File "app/db.py", line 12, in migrate
    cursor.execute("SELECT user_id FROM accounts")
sqlite3.OperationalError: no such column: user_id
"""


def _advise(tmp_path: Path, log_text: str | None) -> dict:
    if log_text is None:
        return investigate.run_operational_advisor(tmp_path)
    log = tmp_path / "ci.log"
    log.write_text(log_text, encoding="utf-8")
    return investigate.run_operational_advisor(tmp_path, log_path=log)


def test_no_log_and_no_other_evidence_reads_not_run(tmp_path: Path) -> None:
    report = _advise(tmp_path, None)

    assert report["verdict"] == "NOT_RUN"
    assert report["shared_verdict"]["decision"] == "NOT_RUN"
    assert any("--log" in reason for reason in report["reasons"])
    assert "release ready" not in investigate.render_advisor_markdown(report)


def test_a_log_that_does_not_exist_reads_not_run(tmp_path: Path) -> None:
    report = investigate.run_operational_advisor(tmp_path, log_path=tmp_path / "missing.log")

    assert report["verdict"] == "NOT_RUN"
    assert any("missing.log" in reason for reason in report["reasons"])


def test_a_keyerror_in_a_passing_log_is_not_a_blocker(tmp_path: Path) -> None:
    report = _advise(tmp_path, PASSING_LOG_WITH_KEYERROR)

    assert report["verdict"] == "SHIP"
    assert not any(s["severity"] == "BLOCKER" for s in report["suggestions"])


def test_a_log_with_no_test_result_reads_not_run(tmp_path: Path) -> None:
    report = _advise(tmp_path, "deploy step finished; thread pool and clock synced\n")

    assert report["verdict"] == "NOT_RUN"
    assert not any(s["severity"] == "BLOCKER" for s in report["suggestions"])


def test_a_failing_test_is_a_blocker_named_by_its_exception(tmp_path: Path) -> None:
    report = _advise(tmp_path, FAILING_KEYERROR_LOG)

    assert report["verdict"] == "NO_SHIP"
    [card] = report["suggestions"]
    assert card["severity"] == "BLOCKER"
    assert card["location"] == "tests/test_table.py::test_lookup"
    assert "KeyError: 'missing'" in card["evidence"]
    # A KeyError on a dict is not a missing environment variable.
    assert card["category"] != investigate.CATEGORY_CONFIG_PARITY_GAP


def test_a_keyerror_reading_the_environment_is_a_config_gap(tmp_path: Path) -> None:
    [card] = _advise(tmp_path, ENV_KEYERROR_LOG)["suggestions"]

    assert card["category"] == investigate.CATEGORY_CONFIG_PARITY_GAP
    assert card["severity"] == "BLOCKER"


def test_a_plain_traceback_is_parsed(tmp_path: Path) -> None:
    report = _advise(tmp_path, PLAIN_TRACEBACK)

    assert report["verdict"] == "NO_SHIP"
    [card] = report["suggestions"]
    assert card["category"] == investigate.CATEGORY_DESTRUCTIVE_MIGRATION
    assert "OperationalError" in card["evidence"]
