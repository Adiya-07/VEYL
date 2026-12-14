import unittest
from unittest.mock import Mock, patch
from veyl.desktop_context import desktop_context
from veyl.app_commands import run_app_command


class DesktopContextTests(unittest.TestCase):
    def test_combined(self):
        result = desktop_context(lambda: "Editor", lambda: "2 displays", lambda: "Browser")
        for value in ("Editor", "2 displays", "Browser", "different moments"):
            self.assertIn(value, result)

    def test_partial_failure(self):
        result = desktop_context(Mock(side_effect=OSError("private")), lambda: "display", lambda: "window")
        self.assertIn("Foreground:\nUnavailable.", result)
        self.assertIn("display", result)
        self.assertNotIn("private", result)

    def test_each_reader_once(self):
        readers = [Mock(return_value="ok") for _ in range(3)]
        desktop_context(*readers)
        for reader in readers:
            reader.assert_called_once_with()

    @patch("veyl.app_commands.desktop_context", return_value="context")
    def test_dispatch(self, read):
        controller = Mock()
        self.assertEqual(run_app_command("show desktop context", controller), "context")
        self.assertIsNone(run_app_command("don't describe desktop", controller))
        read.assert_called_once_with()
        controller.open.assert_not_called()
        controller.close.assert_not_called()
