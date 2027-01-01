"""Help is local, accurate and cannot become an accidental mutation."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.conversion import ROUTES
from veyl.help_commands import run_help_command
from veyl.path_policy import AccessPolicy
from veyl.session import SessionContext
from veyl.router import route_request
from veyl.window import VeylWindow


class HelpTests(unittest.TestCase):
    def test_overview_topics_and_exact_conversion_registry(self):
        for phrase in ("help", "commands", "what can you do?", "please show commands"):
            self.assertIn("help conversion", run_help_command(phrase))
        for topic in ("files", "pdf", "convert", "recovery", "permissions", "apps", "screen", "workflows", "memory"):
            reply = run_help_command(f"help {topic}")
            self.assertTrue(reply)
            self.assertNotIn("Unknown help topic", reply)
        reply = run_help_command("help conversion")
        rows = dict(line.strip().split(": ", 1) for line in reply.splitlines()
                    if line.startswith("  ") and ": " in line)
        self.assertEqual({(source, target) for source, outputs in rows.items() for target in outputs.split(", ")},
                         set(ROUTES))
        self.assertIn("empty extensionless", reply)
        self.assertIn("Unknown help topic", run_help_command("help unknown"))

    def test_help_does_not_rewrite_real_file_commands(self):
        for phrase in ('find help.txt', 'create a file called help', 'rename help to commands', 'do not help'):
            self.assertIsNone(run_help_command(phrase))

    def test_router_help_never_invokes_model_or_executor(self):
        planner = Mock()
        context = SessionContext(Mock())
        for phrase in ("help", "help conversion", "help delete everything"):
            reply = route_request(phrase, planner=planner, context=context, apps=Mock(),
                                  window_session=Mock(), read_command=Mock(), request_user=Mock())
            self.assertTrue(reply)
        planner.understand.assert_not_called()
        context.executor.assert_not_called()

    def test_help_cancels_pending_slot_or_type_but_keeps_verified_file(self):
        td = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(td.cleanup)
        root = Path(td.name).resolve()
        file = root / "report.txt"
        file.write_text("fixture")
        context = SessionContext(Mock())
        with patch.object(AccessPolicy, "load", return_value=AccessPolicy({str(root): "read_write"})):
            context.remember(file)
            context.language_dialogue = Mock()
            context.file_choice = Mock()
            self.assertIn("Files and folders", context.handle("help files"))
            self.assertEqual(context.resolve(), file)
            self.assertIsNone(context.language_dialogue)
            self.assertIsNone(context.file_choice)
            context.offer_creation_type(root / "draft")
            self.assertIn("help conversion", context.handle("help"))
            self.assertIsNone(context.creation_type)
            self.assertIsNone(context.handle("pdf"))
        context.executor.assert_not_called()

    def test_gui_help_before_a_pending_dialogue(self):
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = SessionContext(Mock())
        gui.context.language_dialogue = Mock()
        gui.planner, gui.apps, gui.window_session = Mock(), Mock(), Mock()
        self.assertIn("Windows screen", gui.run("help screen"))
        self.assertIsNone(gui.context.language_dialogue)
        gui.planner.understand.assert_not_called()
        gui.context.executor.assert_not_called()
