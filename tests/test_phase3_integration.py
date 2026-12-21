"""Regression checks for desktop context and frontend integration."""
import unittest
from unittest.mock import Mock, patch

from veyl.app_commands import run_app_command
from veyl.path_policy import PathDenied
from veyl.window_control import Target
from veyl.window_session import WindowSession


class Phase3IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.target = Target(10, 20, 30, "Editor")
        self.backend.snapshot.return_value = [self.target]
        self.backend.apply.return_value = True
        self.clock = Mock(return_value=100)
        self.session = WindowSession(clock=self.clock, backend_factory=lambda: self.backend)

    def test_expiration_during_confirmation(self):
        self.session.remember("editor")

        def approve(_):
            self.clock.return_value = 220
            return "y"

        with self.assertRaises(PathDenied):
            self.session.follow("focus", request_user=approve)
        self.backend.apply.assert_not_called()
        self.assertIsNone(self.session.target)

    def test_reference_cleared_during_confirmation(self):
        self.session.remember("editor")

        def approve(_):
            self.session.clear()
            return "y"

        with self.assertRaises(PathDenied):
            self.session.follow("restore", request_user=approve)
        self.backend.apply.assert_not_called()

    def test_negated_command_clears_window_reference(self):
        self.session.remember("editor")
        self.assertIsNone(run_app_command("don't minimize that window", Mock(), window_session=self.session))
        self.assertIsNone(self.session.target)
        self.backend.apply.assert_not_called()

    def test_frontend_instances_do_not_share_context(self):
        self.session.remember("editor")
        other = WindowSession(clock=self.clock, backend_factory=lambda: self.backend)
        with self.assertRaises(PathDenied):
            other.follow("focus")
        self.backend.apply.assert_not_called()

    def test_gui_command_path(self):
        from veyl.window import VeylWindow
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = Mock()
        gui.context.handle.return_value = None
        gui.apps = Mock()
        gui.planner = Mock()
        gui.window_session = self.session
        gui.confirm = Mock(return_value="y")
        self.assertIn("Remembered", gui.run("remember window Editor"))
        self.assertIn("requested", gui.run("minimize that window"))
        gui.confirm.assert_called_once()
        self.backend.apply.assert_called_once_with("minimize", self.target)
        gui.context.handle.return_value = "Context cleared."
        gui.run("Clear  context!")
        self.assertIsNone(self.session.target)
        gui.apps.forget.assert_called_once()
        gui.apps.open.assert_not_called()

    def test_cli_command_path(self):
        from veyl import main
        ctx = Mock()
        ctx.handle.return_value = None
        policy = Mock()
        policy.visible.return_value = False
        answers = ["remember window Editor", "minimize that window", "y", "clear context!", "quit"]
        with patch.object(main, "cleanup_expired"), \
             patch.object(main.AccessPolicy, "load", return_value=policy), \
             patch.object(main, "OllamaPlanner"), \
             patch.object(main, "AppController") as apps, \
             patch.object(main, "SessionContext", return_value=ctx), \
             patch.object(main, "WindowSession", return_value=self.session), \
             patch.object(main, "handle_permission", return_value=False), \
             patch.object(main, "handle_recovery", return_value=False), \
             patch.object(main, "handle_undo", return_value=False), \
             patch("builtins.input", side_effect=answers), \
             patch("builtins.print"):
            ctx.handle.side_effect = lambda command: "Context cleared." if command == "clear context!" else None
            main.main()
        self.backend.apply.assert_called_once_with("minimize", self.target)
        self.assertIsNone(self.session.target)
        apps.return_value.forget.assert_called_once()
