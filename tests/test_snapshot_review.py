"""Exercise complete and partial test copies without importing their contents."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sdetkit.snapshot_review import assess


def _put(root: Path, name: str, data: bytes = b"assert False\n") -> Path:
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    return file


class SnapshotReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name) / "base"
        self.copy = Path(folder.name) / "copy"
        for root in (self.base, self.copy):
            _put(root, "tests/test_main.py")
            _put(root, "tests/data/café.bin", b"\x00\xff")
            _put(root, ".config", b"quiet=1\r\n")

    def test_inventory_is_stable_and_relative(self) -> None:
        first = assess(self.base, self.copy, ["tests", ".config"])
        second = assess(self.base, self.copy, [".config", "tests"])
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "VERIFIED")
        self.assertEqual(first["counts"]["unchanged"], 3)
        self.assertEqual(first["base_sha256"], first["snapshot_sha256"])
        self.assertEqual(len(first["base_sha256"]), 64)
        self.assertNotIn(str(self.base), str(first))

    def test_missing_changed_and_unique_rename_are_distinct(self) -> None:
        (self.copy / "tests/test_main.py").rename(self.copy / "tests/test_other.py")
        _put(self.copy, "tests/data/café.bin", b"\x00\xfe")
        (self.copy / ".config").unlink()
        result = assess(self.base, self.copy, [])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["missing"], [".config", "tests/test_main.py"])
        self.assertEqual(result["changed"], ["tests/data/café.bin"])
        self.assertEqual(result["added"], ["tests/test_other.py"])
        self.assertEqual(
            result["renamed"], [{"from": "tests/test_main.py", "to": "tests/test_other.py"}]
        )
        self.assertEqual(result["counts"]["unchanged"], 0)
        self.assertNotEqual(result["base_sha256"], result["snapshot_sha256"])

    def test_extra_files_require_review_only_in_selected_scope(self) -> None:
        _put(self.copy, "tests/test_extra.py")
        self.assertEqual(assess(self.base, self.copy, ["tests"])["status"], "REVIEW")
        self.assertEqual(assess(self.base, self.copy, [".config"])["status"], "VERIFIED")
        self.assertEqual(assess(self.base, self.copy, ["tests/test_main.py"])["status"], "VERIFIED")

    def test_multiple_identical_files_do_not_prove_a_rename(self) -> None:
        (self.copy / "tests/test_main.py").unlink()
        _put(self.copy, "tests/a.py")
        _put(self.copy, "tests/b.py")
        result = assess(self.base, self.copy, ["tests"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["renamed"], [])
        self.assertEqual(result["missing"], ["tests/test_main.py"])

    def test_incomplete_selection_cannot_pass_by_comparing_a_subset(self) -> None:
        for selection in [
            ["tests", "tests"],
            ["tests/test_main.py", "tests"],
            ["tests", "absent"],
            [".."],
            ["/tmp"],
            [r"..\file"],
            ["C:/file"],
            [""],
            ["."],
            ["tests/../.config"],
            ["tests//data"],
            ["tests/./data"],
            ["tests/"],
            ["tests\x00"],
        ]:
            with self.subTest(selection=selection):
                result = assess(self.base, self.copy, selection)
                self.assertEqual(result["status"], "INCOMPLETE")
                self.assertTrue(result["reasons"])
                self.assertTrue(result["next_action"])

    def test_empty_missing_or_overlapping_roots_cannot_pass(self) -> None:
        empty = self.copy.parent / "empty"
        empty.mkdir()
        for base, copy in [
            (empty, self.copy),
            (self.base, self.copy / "absent"),
            (self.base, self.base),
            (self.base, self.base / "tests"),
            (self.copy / "tests", self.copy),
        ]:
            self.assertEqual(assess(base, copy, [])["status"], "INCOMPLETE")
        result = assess(self.base, empty, ["tests"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["missing"], ["tests/data/café.bin", "tests/test_main.py"])

    def test_unreadable_file_never_counts_as_a_match(self) -> None:
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(assess(self.base, self.copy, [])["status"], "INCOMPLETE")

    def test_symlinks_are_rejected_at_each_level(self) -> None:
        alias = self.copy / "tests/link"
        try:
            alias.symlink_to(self.base / "tests", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("requires symlink support")
        for paths in [[], ["tests"], ["tests/link/test_main.py"]]:
            self.assertEqual(assess(self.base, self.copy, paths)["status"], "INCOMPLETE")
        self.assertEqual(assess(self.base, alias, [])["status"], "INCOMPLETE")
        alias.unlink()
        (self.copy / "tests/test_main.py").unlink()
        (self.copy / "tests/test_main.py").symlink_to(self.base / "tests/test_main.py")
        self.assertEqual(assess(self.base, self.copy, [])["status"], "INCOMPLETE")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires named pipes")
    def test_non_regular_files_are_never_read(self) -> None:
        os.mkfifo(self.copy / "tests/pipe")
        self.assertEqual(assess(self.base, self.copy, ["tests"])["status"], "INCOMPLETE")
