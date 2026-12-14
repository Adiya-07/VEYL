import unittest
from unittest.mock import Mock, patch
from veyl.window_details import inspect_window
from veyl.window_control import Target
from veyl.path_policy import PathDenied
from veyl.app_commands import run_app_command


class WindowDetailsTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.target = Target(1, 2, 3, "Editor")
        self.backend.snapshot.return_value = [self.target]
        self.details = Mock(return_value=("normal", (-100, 0, 700, 600)))

    def test_geometry(self):
        result = inspect_window("editor", self.backend, self.details)
        self.assertIn("800 x 600", result)
        self.assertIn("normal", result)
        self.backend.apply.assert_not_called()

    def test_ambiguous(self):
        self.backend.snapshot.return_value *= 2
        with self.assertRaises(PathDenied):
            inspect_window("editor", self.backend, self.details)
        self.details.assert_not_called()

    def test_stale(self):
        self.backend.snapshot.side_effect = [[self.target], []]
        with self.assertRaises(PathDenied):
            inspect_window("editor", self.backend, self.details)

    def test_invalid_bounds(self):
        self.details.return_value = ("normal", (10, 10, 0, 0))
        with self.assertRaises(PathDenied):
            inspect_window("editor", self.backend, self.details)

    @patch("veyl.app_commands.inspect_window", return_value="details")
    def test_dispatch(self, inspect):
        controller = Mock()
        self.assertEqual(run_app_command("inspect window Editor", controller), "details")
        self.assertIsNone(run_app_command("don't inspect window Editor", controller))
        inspect.assert_called_once_with("Editor")
        controller.open.assert_not_called()
        controller.close.assert_not_called()
