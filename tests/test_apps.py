import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.apps import AppController
from veyl.app_commands import run_app_command
from veyl.path_policy import PathDenied


class AppTests(unittest.TestCase):
    def setUp(self):
        self.apps = AppController()
        self.yes = lambda _: "y"
        self.process = Mock()
        self.process.poll.return_value = None
        p = patch("veyl.apps._executable", return_value=Path("/windows/System32/notepad.exe"))
        p.start()
        self.addCleanup(p.stop)
        p = patch("veyl.apps._launch", return_value=self.process)
        self.launch = p.start()
        self.addCleanup(p.stop)
        p = patch("veyl.apps._request_close", return_value=1)
        self.close = p.start()
        self.addCleanup(p.stop)

    def test_launch_close_context(self):
        self.assertIn("Launch requested", run_app_command("yo open notepad real quick", self.apps, request_user=self.yes))
        self.assertIn("already", run_app_command("open notepad", self.apps, request_user=self.yes))
        self.launch.assert_called_once()
        self.assertIn("Close requested", run_app_command("bro close that app", self.apps, request_user=self.yes))
        self.close.assert_called_once_with(self.process)
        self.process.terminate.assert_not_called()
        self.process.kill.assert_not_called()

    def test_cancel_and_unowned(self):
        self.assertIn("cancelled", run_app_command("launch notepad", self.apps, request_user=lambda _: None))
        self.launch.assert_not_called()
        self.assertIn("refused", run_app_command("close notepad", self.apps, request_user=self.yes))
        self.close.assert_not_called()

    def test_refuses_raw_commands_and_negation(self):
        for text in ("launch powershell", "open cmd.exe /c echo test", "don't open notepad",
                     "open notepad and close paint"):
            self.assertIsNone(run_app_command(text, self.apps, request_user=self.yes))
        self.launch.assert_not_called()

    def test_explorer_not_closed(self):
        run_app_command("open explorer", self.apps, request_user=self.yes)
        self.assertIn("manually", run_app_command("close explorer", self.apps, request_user=self.yes))
        self.close.assert_not_called()

    def test_list_and_exited_process(self):
        self.assertIn("notepad: available", run_app_command("list apps", self.apps))
        run_app_command("open notepad", self.apps, request_user=self.yes)
        self.process.poll.return_value = 0
        self.assertIn("refused", run_app_command("close that app", self.apps, request_user=self.yes))
        self.close.assert_not_called()

    def test_grounded_model_app_command(self):
        classify = Mock(return_value='{"intent":"open","application":"notepad"}')
        result = run_app_command("could you fire up notepad for me", self.apps,
                                 classify=classify, request_user=self.yes)
        self.assertIn("Launch requested", result)
        classify.assert_called_once()
        classify.return_value = '{"intent":"close","application":"paint"}'
        result = run_app_command("could you shut notepad for me", self.apps,
                                 classify=classify, request_user=self.yes)
        self.assertIn("refused", result)
        self.close.assert_not_called()
        self.assertIn("Specify", run_app_command("close it", self.apps, request_user=self.yes))

    def test_forget_preserves_process_but_refuses_pronoun(self):
        self.apps.open("notepad", request_user=self.yes)
        self.apps.forget()
        with self.assertRaisesRegex(PathDenied, "No current application"):
            self.apps.close("that app", request_user=self.yes)
        self.close.assert_not_called()
        self.assertIs(self.apps.processes["notepad"], self.process)
        self.apps.close("notepad", request_user=self.yes)
        self.close.assert_called_once_with(self.process)

    def test_negation_clears_current_app(self):
        self.apps.open("notepad", request_user=self.yes)
        self.assertIsNone(run_app_command("don't close that app", self.apps))
        self.assertIsNone(self.apps.current)
        self.close.assert_not_called()

    def test_close_refuses_replaced_process(self):
        self.apps.open("notepad", request_user=self.yes)
        def approve(_):
            self.apps.processes["notepad"] = Mock()
            return "y"
        with self.assertRaisesRegex(PathDenied, "process changed"):
            self.apps.close("notepad", request_user=approve)
        self.close.assert_not_called()
