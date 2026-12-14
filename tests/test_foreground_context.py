import unittest
from unittest.mock import Mock, patch
from veyl.foreground_context import foreground_window
from veyl.window_control import Target
from veyl.app_commands import run_app_command


class ForegroundTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.backend.snapshot.return_value = [Target(1, 2, 3, "Editor\nDocument")]

    def test_current_window(self):
        self.assertIn("Editor Document (PID 2)", foreground_window(self.backend, lambda: 1))
        self.backend.apply.assert_not_called()

    def test_no_foreground(self):
        self.assertIn("No foreground", foreground_window(self.backend, lambda: None))
        self.backend.snapshot.assert_not_called()

    def test_changed_foreground(self):
        self.assertIn("changed", foreground_window(self.backend, Mock(side_effect=[1, 2])))

    def test_unknown_handle(self):
        self.assertIn("unavailable", foreground_window(self.backend, lambda: 9))

    @patch("veyl.app_commands.foreground_window", return_value="context")
    def test_command(self, read):
        controller = Mock()
        self.assertEqual(run_app_command("what app is active?", controller), "context")
        self.assertIsNone(run_app_command("don't show active window", controller))
        read.assert_called_once_with()
        controller.open.assert_not_called()
        controller.close.assert_not_called()
