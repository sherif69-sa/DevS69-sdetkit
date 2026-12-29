"""Static test design findings must distinguish wrong examples from valid alternatives."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from sdetkit.assertion_review import analyze


class TestAssertionReview(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test_orders.py"

    def rules(self, source: str) -> list[str]:
        self.path.write_text(dedent(source).lstrip(), encoding="utf-8")
        return [item["rule"] for item in analyze(self.path)]

    def test_alias_from_normalized_query(self) -> None:
        snippet = r"""
            def lookup(sql):
                key = " ".join(str(sql).casefold().split())
                return re.search(r"as\s+(\w+)", key)
        """
        self.assertEqual(self.rules(snippet), ["sql_alias_case"])
        self.assertEqual(self.rules(snippet.replace(", key)", ", sql, re.I)")), [])
        self.assertEqual(self.rules(snippet.replace("(\\w+)", "text")), [])

    def test_pattern_scope_and_reassignment(self) -> None:
        source = r"""
            alias = re.compile(r"AS\s+(?P<label>\w+)", re.I)
            def column(query):
                return alias.search(query.upper())
            def other(query):
                raw = query.lower()
                raw = query
                return alias.search(raw)
        """
        self.assertEqual(self.rules(source), ["sql_alias_case"])
        self.assertEqual(analyze(self.path)[0]["line"], 3)
        self.assertEqual(self.rules(source.replace("query.upper()", "query")), [])

    def test_unchecked_loop(self) -> None:
        snippet = """
            def test_items():
                rows = get_rows()
                for row in rows:
                    assert row.id == 42
        """
        self.assertEqual(self.rules(snippet), ["empty_loop"])
        self.assertEqual(
            self.rules(
                snippet.replace("rows = get_rows()", "rows = get_rows(); assert len(rows) == 2")
            ),
            [],
        )
        self.assertEqual(self.rules(snippet.replace("in rows:", "in [first, second]:")), [])
        self.assertEqual(
            self.rules("def test_ok(): assert all(x.ok for x in result)"), ["empty_loop"]
        )

    def test_callback_must_run(self) -> None:
        source = """
            def test_event():
                seen = []
                def on_item(item):
                    seen.append(item)
                    assert item.done
                watch(on_item)
        """
        self.assertEqual(self.rules(source), ["unverified_callback"])
        self.assertEqual(
            self.rules(source.rstrip() + "\n                assert len(seen) == 1\n"), []
        )
        self.assertEqual(self.rules(source.replace("watch(on_item)", "on_item(example)")), [])

    def test_broad_exception_and_specific_exception(self) -> None:
        for call in ["pytest.raises(Exception)", "self.assertRaises(BaseException)"]:
            sample = f"def test_order():\n    with {call}:\n        place_order(-1)"
            self.assertEqual(self.rules(sample), ["broad_exception"])
            self.assertEqual(
                self.rules(
                    sample.replace("BaseException", "ValueError").replace("Exception", "ValueError")
                ),
                [],
            )
        self.assertEqual(
            self.rules("def test_error():\n    try: go()\n    except: pass"), ["broad_exception"]
        )
        self.assertEqual(
            self.rules(
                "def test_error():\n    try: go()\n    except Exception: raise\n    assert ok"
            ),
            [],
        )

    def test_patch_inside_thread_target(self) -> None:
        source = """
            def worker():
                with mock.patch("service.current"):
                    work()
            def test_concurrent():
                thread = Thread(target=worker)
                thread.start()
                thread.join()
                assert ready()
        """
        self.assertEqual(self.rules(source), ["threaded_patch"])
        self.assertEqual(self.rules(source.replace("target=worker", "target=another")), [])
        self.assertEqual(self.rules(source.replace("mock.patch", "local_resource")), [])

    def test_mock_outside_callback(self) -> None:
        self.assertEqual(
            self.rules("""
            def test_jobs():
                def worker(item):
                    return calculate(item)
                with patch("service.read"), ThreadPoolExecutor() as pool:
                    assert list(pool.map(worker, [1, 2])) == [2, 4]
        """),
            [],
        )

    def test_missing_assertion_and_local_helpers(self) -> None:
        self.assertEqual(self.rules("def test_process(): run()"), ["missing_assertion"])
        self.assertEqual(self.rules("def test_ok(): assert True"), ["missing_assertion"])
        self.assertEqual(
            self.rules("def check(): assert status()\nasync def test_ok(): check()"), []
        )
        self.assertEqual(self.rules("def test_mock(): fake.assert_called_once()"), [])
        self.assertEqual(self.rules("def test_optional(): pytest.skip('optional')"), [])
        self.assertEqual(
            self.rules("class TestOrder:\n    def test_valid(self): self.assertTrue(valid)"), []
        )

    def test_static_only_and_stable_output(self) -> None:
        source = "raise RuntimeError('must never run')\ndef test_order():\n    run()"
        self.assertEqual(self.rules(source), ["missing_assertion"])
        rows = analyze(self.path)
        self.assertEqual(rows, analyze(self.path))
        self.assertEqual(self.path.read_text(encoding="utf-8"), source)
        self.assertEqual(set(rows[0]), {"rule", "line", "message", "fix"})
        self.assertEqual(rows[0]["line"], 2)
        self.assertTrue(rows[0]["message"] and rows[0]["fix"])

    def test_bad_input_is_not_a_clean_result(self) -> None:
        with self.assertRaises(ValueError):
            analyze(self.path)
        for bad in (b"def test_invalid(", b"\xff", b""):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                analyze(self.path)
