import unittest
from unittest.mock import Mock, patch

from veyl.running_windows import RunningWindow, discover_windows, format_windows
from veyl.app_commands import run_app_command


class RunningWindowTests(unittest.TestCase):
    def test_snapshot_cleans_and_deduplicates(self):
        rows = [RunningWindow("Chrome\nTab", 12), RunningWindow("Chrome Tab", 12),
                RunningWindow("", 5), RunningWindow("Invalid", 0)]
        self.assertEqual(discover_windows(lambda: rows), ((RunningWindow("Chrome Tab", 12),), False))

    def test_search_is_case_insensitive(self):
        snapshot = ((RunningWindow("Chrome", 12), RunningWindow("Editor", 15)), False)
        result = format_windows(snapshot, "chrome")
        self.assertIn("Chrome", result)
        self.assertNotIn("Editor", result)

    def test_limit(self):
        with patch("veyl.running_windows.MAX_WINDOWS", 1):
            snapshot = discover_windows(lambda: [RunningWindow("A", 1), RunningWindow("B", 2)])
        self.assertTrue(snapshot[1])
        self.assertIn("incomplete", format_windows(snapshot))

    def test_commands_are_read_only(self):
        controller = Mock()
        snapshot = ((RunningWindow("Chrome", 12),), False)
        with patch("veyl.app_commands.discover_windows", return_value=snapshot):
            for command in ("list running apps", "show open windows", "find window chrome",
                            "is Chrome running?", "what apps are currently open?"):
                self.assertIn("Chrome", run_app_command(command, controller))
            self.assertIsNone(run_app_command("don't list running apps", controller))
        controller.open.assert_not_called()
        controller.close.assert_not_called()

    def test_failure_is_reported(self):
        with patch("veyl.app_commands.discover_windows", side_effect=OSError("unavailable")):
            self.assertIn("refused", run_app_command("list running apps", Mock()))
