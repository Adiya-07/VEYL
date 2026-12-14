import unittest
from unittest.mock import Mock, patch
from veyl.window_session import WindowSession
from veyl.window_control import Target
from veyl.path_policy import PathDenied
from veyl.app_commands import run_app_command


class WindowSessionTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.target = Target(10, 20, 30, "Editor")
        self.backend.snapshot.return_value = [self.target]
        self.backend.apply.return_value = True
        self.clock = Mock(return_value=100)
        self.session = WindowSession(clock=self.clock, backend_factory=lambda: self.backend)

    def test_follow_requires_reference(self):
        with self.assertRaises(PathDenied):
            self.session.follow("minimize")
        self.backend.apply.assert_not_called()

    def test_remember_and_confirm_follow(self):
        self.session.remember("editor")
        approve = Mock(return_value="y")
        self.assertIn("requested", self.session.follow("minimize", request_user=approve))
        approve.assert_called_once()
        self.backend.apply.assert_called_once_with("minimize", self.target)

    def test_cancel(self):
        self.session.remember("editor")
        self.assertIn("cancelled", self.session.follow("focus", request_user=lambda _: "n"))
        self.backend.apply.assert_not_called()

    def test_replacement_before_approval(self):
        self.session.remember("editor")
        self.backend.snapshot.return_value = [Target(10, 99, 30, "Editor")]
        approve = Mock(return_value="y")
        with self.assertRaises(PathDenied):
            self.session.follow("focus", request_user=approve)
        approve.assert_not_called()
        self.backend.apply.assert_not_called()
        self.assertIsNone(self.session.target)

    def test_replacement_after_approval(self):
        self.session.remember("editor")
        def approve(_):
            self.backend.snapshot.return_value = [Target(10, 99, 30, "Editor")]
            return "y"
        with self.assertRaises(PathDenied):
            self.session.follow("focus", request_user=approve)
        self.backend.apply.assert_not_called()

    def test_expiry(self):
        self.session.remember("editor")
        self.clock.return_value = 220
        with self.assertRaises(PathDenied):
            self.session.follow("restore")
        self.backend.apply.assert_not_called()
        self.assertIsNone(self.session.target)

    def test_ambiguous_selection_clears_reference(self):
        self.session.remember("editor")
        self.backend.snapshot.return_value.append(Target(11, 20, 30, "Editor two"))
        with self.assertRaises(PathDenied):
            self.session.remember("editor")
        self.assertIsNone(self.session.target)

    def test_dispatch_and_forget(self):
        controller = Mock()
        kwargs = {"window_session": self.session}
        self.assertIn("Remembered", run_app_command("remember window Editor", controller, **kwargs))
        self.assertIsNone(run_app_command("don't minimize that window", controller, **kwargs))
        self.assertIn("cleared", run_app_command("forget that window", controller, **kwargs))
        self.assertIn("refused", run_app_command("minimize that window", controller, **kwargs))
        controller.open.assert_not_called()
        controller.close.assert_not_called()
        self.backend.apply.assert_not_called()

    @patch("veyl.window_details._details", return_value=("normal", (0, 0, 800, 600)))
    def test_inspect_reference(self, details):
        self.session.remember("editor")
        self.assertIn("800 x 600", self.session.follow("inspect"))
        details.assert_called_once_with(self.backend, self.target)
        self.backend.apply.assert_not_called()
