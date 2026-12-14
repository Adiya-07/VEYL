import unittest
from unittest.mock import Mock, patch
from veyl.display_context import display_inventory
from veyl.path_policy import PathDenied
from veyl.app_commands import run_app_command


class DisplayContextTests(unittest.TestCase):
    def test_multiple_displays(self):
        result = display_inventory(lambda: [(0, 0, 1920, 1080), (-1280, 0, 0, 1024)])
        self.assertIn("Detected displays: 2", result)
        self.assertIn("1280 x 1024, origin (-1280, 0)", result)
        self.assertIn("1920 x 1080", result)

    def test_empty(self):
        self.assertEqual(display_inventory(lambda: []), "No displays detected.")

    def test_invalid(self):
        with self.assertRaises(PathDenied):
            display_inventory(lambda: [(0, 0, 0, 10)])

    def test_limit(self):
        with self.assertRaises(PathDenied):
            display_inventory(lambda: [(0, 0, 1, 1)] * 65)

    @patch("veyl.app_commands.display_inventory", return_value="displays")
    def test_dispatch(self, read):
        controller = Mock()
        self.assertEqual(run_app_command("list monitors", controller), "displays")
        self.assertIsNone(run_app_command("don't list monitors", controller))
        read.assert_called_once_with()
        controller.open.assert_not_called()
        controller.close.assert_not_called()
