"""Bounded directory enumeration and audit history display."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from veyl import executor, tools
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.session import SessionContext


class BoundedSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.policy = AccessPolicy({str(self.base): "read_write"})
        self.enterContext(patch("veyl.tools.AccessPolicy.load", return_value=self.policy))
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.base / name).write_text("test")

    def test_scan_budget_refuses_instead_of_returning_partial_matches(self):
        with patch.object(tools, "MAX_SCAN_ENTRIES", 2):
            for action in (lambda: tools.search_files(str(self.base), "*.txt"),
                           lambda: tools.list_directory(str(self.base))):
                with self.assertRaisesRegex(PathDenied, "No partial results"):
                    action()

    def test_result_budget_refuses_even_if_scan_is_within_budget(self):
        with patch.object(tools, "MAX_SCAN_RESULTS", 2):
            with self.assertRaisesRegex(PathDenied, "result limit"):
                tools.search_files(str(self.base), "*.txt")
            with self.assertRaisesRegex(PathDenied, "result limit"):
                tools.list_directory(str(self.base))
            self.assertEqual(tools.search_files(str(self.base), "a.txt"), [str(self.base / "a.txt")])

    def test_failed_scan_cannot_leave_a_previous_selection_active(self):
        context = SessionContext(executor.execute_tool_call)
        args = {"directory": str(self.base), "pattern": "a.txt", "recursive": True}
        with patch.object(executor, "_log"):
            self.assertIn("result", context.execute("search_files", args))
            self.assertTrue(context.selection)
            with patch.object(tools, "MAX_SCAN_ENTRIES", 2):
                self.assertIn("No partial results", context.execute("search_files", args)["error"])
        self.assertFalse(context.selection)
        self.assertIn("Search failed", context.selection_notice)


class HistoryReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "history.jsonl"
        self.enterContext(patch.object(executor, "LOG_PATH", self.path))

    def record(self, action):
        return json.dumps({"timestamp": "today", "status": "executed", "action": action}).encode() + b"\n"

    def test_missing_and_empty_history_and_invalid_limit(self):
        self.assertEqual(executor.history_text(), "No history yet.")
        self.path.touch()
        self.assertEqual(executor.history_text(), "No history yet.")
        for limit in (0, -1, 101, True, "20"):
            self.assertIn("between 1 and 100", executor.history_text(limit))

    def test_tail_does_not_load_old_oversized_records_or_leak_control_characters(self):
        self.path.write_bytes(b"x"*10000 + b"\n" + self.record("old") +
                              self.record("recent café") + b'not json\n' +
                              self.record("name\x1b\nforged"))
        with patch.object(executor, "HISTORY_SCAN_BYTES", 400), patch.object(Path, "read_text", side_effect=AssertionError):
            output = executor.history_text(3)
        self.assertIn("recent café", output)
        self.assertIn("Skipped invalid", output)
        self.assertIn("name  forged", output)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("old", output)
        self.assertEqual(len(output.splitlines()), 3)

    def test_oversized_entry_skipped_but_following_record_shown(self):
        self.path.write_bytes(self.record("x"*1000) + self.record("recent"))
        with patch.object(executor, "HISTORY_ENTRY_BYTES", 200):
            output = executor.history_text()
        self.assertIn("Skipped invalid or oversized", output)
        self.assertIn("recent", output)
