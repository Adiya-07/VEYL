"""Test launch authorization without executing any third-party binary."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.apps import AppController
from veyl.app_commands import run_app_command
from veyl.path_policy import PathDenied


class RegisteredLaunchTests(unittest.TestCase):
    def setUp(self):
        self.apps = AppController()
        self.record = {"alias": "vs code", "path": str(Path.cwd() / "Code.exe"),
                       "fingerprint": {"sha256": "a" * 64}}
        for name in ("veyl.app_registry.registered_names", "veyl.app_commands.registered_names"):
            p = patch(name, return_value=("vs code",))
            p.start()
            self.addCleanup(p.stop)
        p = patch("veyl.app_registry.registered_app", return_value=self.record)
        self.lookup = p.start()
        self.addCleanup(p.stop)
        p = patch("veyl.apps._require_windows")
        p.start()
        self.addCleanup(p.stop)
        p = patch("veyl.apps._launch")
        self.launch = p.start()
        self.launch.return_value.poll.return_value = None
        self.addCleanup(p.stop)

    def test_registered_launch_and_approval(self):
        approve = Mock(return_value="y")
        result = run_app_command("yo open VS Code real quick", self.apps, request_user=approve)
        self.assertIn("Launch requested", result)
        self.assertEqual(self.lookup.call_count, 2)
        self.launch.assert_called_once_with(Path(self.record["path"]))
        self.assertIn(self.record["fingerprint"]["sha256"], approve.call_args.args[0].plan)
        self.assertEqual(self.apps.current, "vs code")

    def test_cancel(self):
        self.assertIn("cancelled", run_app_command("open vs code", self.apps, request_user=lambda _: None))
        self.launch.assert_not_called()
        self.assertIsNone(self.apps.current)

    def test_revoked_during_confirmation(self):
        self.lookup.side_effect = [self.record, PathDenied("Application is not registered.")]
        self.assertIn("refused", run_app_command("open vs code", self.apps, request_user=lambda _: "y"))
        self.launch.assert_not_called()

    def test_changed_registration(self):
        other = dict(self.record, fingerprint={"sha256": "b" * 64})
        self.lookup.side_effect = [self.record, other]
        self.assertIn("changed", run_app_command("open vs code", self.apps, request_user=lambda _: "y"))
        self.launch.assert_not_called()

    def test_no_raw_arguments_or_unknown_exe(self):
        for text in ("open vs code --install-extension evil", "open C:/bad.exe", "open powershell"):
            self.assertIsNone(run_app_command(text, self.apps))
        self.launch.assert_not_called()

    def test_grounded_semantic_launch(self):
        classify = Mock(return_value='{"intent":"open","application":"vs code"}')
        self.assertIn("Launch requested", run_app_command("could you fire up VS Code for me",
                      self.apps, classify=classify, request_user=lambda _: "y"))
        self.launch.assert_called_once()

    def test_model_cannot_invent_target(self):
        classify = Mock(return_value='{"intent":"open","application":"paint"}')
        self.assertIn("refused", run_app_command("could you fire up VS Code for me",
                      self.apps, classify=classify, request_user=lambda _: "y"))
        self.launch.assert_not_called()
