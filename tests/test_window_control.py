import unittest
from unittest.mock import Mock, patch
from veyl.window_control import Target, control_window
from veyl.path_policy import PathDenied
from veyl.app_commands import run_app_command


class WindowControlTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.target = Target(10, 20, 30, "Chrome")
        self.backend.snapshot.return_value = [self.target]

    @patch("veyl.window_control.confirm", return_value=True)
    def test_supported_actions(self, approval):
        for action in ("focus", "minimize", "maximize", "restore"):
            self.assertIn("requested", control_window(action, "chrome", backend=self.backend))
            self.backend.apply.assert_called_with(action, self.target)

    @patch("veyl.window_control.confirm", return_value=False)
    def test_cancel(self, approval):
        self.assertIn("cancelled", control_window("focus", "Chrome", backend=self.backend))
        self.backend.apply.assert_not_called()

    @patch("veyl.window_control.confirm")
    def test_ambiguous(self, approval):
        self.backend.snapshot.return_value.append(Target(11, 20, 30, "Chrome second"))
        with self.assertRaises(PathDenied):
            control_window("focus", "Chrome", backend=self.backend)
        approval.assert_not_called()
        self.backend.apply.assert_not_called()

    @patch("veyl.window_control.confirm", return_value=True)
    def test_stale_identity(self, approval):
        self.backend.snapshot.side_effect = [[self.target], [Target(10, 99, 30, "Chrome")]]
        with self.assertRaises(PathDenied):
            control_window("focus", "Chrome", backend=self.backend)
        self.backend.apply.assert_not_called()

    @patch("veyl.window_control.confirm", return_value=True)
    def test_os_refusal(self, approval):
        self.backend.apply.return_value = False
        self.assertIn("did not accept", control_window("focus", "Chrome", backend=self.backend))

    @patch("veyl.app_commands.control_window")
    def test_command_dispatch(self, control):
        controller = Mock()
        run_app_command("maximize window Chrome", controller)
        control.assert_called_once_with("maximize", "Chrome", request_user=None)
        self.assertIsNone(run_app_command("don't maximize window Chrome", controller))
        controller.open.assert_not_called()
        controller.close.assert_not_called()
