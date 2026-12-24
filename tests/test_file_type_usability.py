"""Regression tests for the actual desktop/terminal usability failures."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from pypdf import PdfReader

from veyl.conversion import convert_file, supported_targets
from veyl.executor import execute_tool_call
from veyl.language import normalize_read_command
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.window import VeylWindow


class FileTypeUsabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.backup = self.root / "backup"
        self.backup.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.enterContext(patch.object(AccessPolicy, "load", return_value=self.policy))
        for module in ("language", "semantic", "conversion_commands"):
            self.enterContext(patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root))
        self.enterContext(patch("veyl.executor._log"))
        self.approve = Mock(return_value="y")
        self.execute = Mock(side_effect=lambda name, args: execute_tool_call(name, args, request_user=self.approve))
        self.context = SessionContext(self.execute)
        self.planner = Mock()
        self.apps = Mock()
        self.window_session = Mock()

    def route(self, text):
        text = normalize_read_command(text)
        contextual = self.context.handle(text)
        if contextual is not None:
            return contextual
        return route_request(text, planner=self.planner, context=self.context,
                             apps=self.apps, window_session=self.window_session,
                             read_command=Mock(), request_user=self.approve)

    def test_permission_read_aliases_do_not_rewrite_mutating_or_quoted_requests(self):
        for text in ("permission", "Permission?", "please show permission", "show me permissions",
                     "check permission", "access rules", "my permissions"):
            with self.subTest(text=text):
                self.assertEqual(normalize_read_command(text), "permissions")
        for text in ("allow access to Permission", "remove permission for Demo",
                     "create a file called permission", "don't show permission",
                     'find "permission"', "permission and delete notes.txt"):
            self.assertEqual(normalize_read_command(text), text)

    def test_gui_singular_permission_uses_local_view(self):
        gui = VeylWindow.__new__(VeylWindow)
        gui.context, gui.planner = self.context, self.planner
        gui.apps, gui.window_session, gui.confirm = self.apps, self.window_session, self.approve
        self.assertIn("read_write", gui.run("permission"))
        self.planner.understand.assert_not_called()
        self.approve.assert_not_called()

    def test_ambiguous_create_asks_then_pdf_requires_fresh_confirmation(self):
        reply = self.route("create a file called example")
        self.assertIn("No file has been created", reply)
        self.assertIn("PDF", reply)
        self.execute.assert_not_called()
        self.approve.assert_not_called()
        self.assertFalse((self.root / "example").exists())
        self.approve.return_value = None
        self.assertIn("declined", self.route("pdf"))
        self.assertFalse((self.root / "example.pdf").exists())
        self.assertIsNone(self.context.creation_type)
        self.approve.return_value = "y"
        self.route("create a file called example")
        self.assertIn("example.pdf", self.route("a pdf file"))
        self.assertEqual(len(PdfReader(self.root / "example.pdf").pages), 1)
        self.assertFalse((self.root / "example").exists())
        self.planner.understand.assert_not_called()

    def test_named_folder_and_intentional_no_extension(self):
        self.assertIn("What type", self.route("create a file called notes in backup"))
        self.assertIn("notes", self.route("no extension"))
        self.assertTrue((self.backup / "notes").is_file())
        self.assertFalse((self.root / "notes").exists())
        self.route("create a file called memo")
        self.assertIn("memo.txt", self.route("TXT"))
        self.assertEqual((self.root / "memo.txt").read_bytes(), b"")

    def test_cancel_invalid_answer_expiry_new_request_and_policy_recheck(self):
        self.route("create a file called cancelled")
        self.assertIn("No file has been created", self.route("yes"))
        self.execute.assert_not_called()
        self.assertIn("cancelled", self.route("cancel"))
        self.assertIsNone(self.context.creation_type)
        self.route("create a file called expired")
        target, _ = self.context.creation_type
        self.context.creation_type = (target, -1)
        self.assertIn("expired", self.route("pdf"))
        self.route("create a file called abandoned")
        self.route("workflow history")
        self.assertIsNone(self.context.creation_type)
        self.assertFalse((self.root / "abandoned.pdf").exists())
        self.route("create a file called blocked")
        self.policy.rules[str(self.root / "blocked.pdf")] = "blocked"
        self.assertIn("blocked", self.route("pdf").lower())
        self.assertFalse((self.root / "blocked.pdf").exists())

    def test_existing_extensionless_empty_file_can_become_pdf_preserving_original(self):
        source = self.root / "example"
        source.touch()
        self.assertEqual(supported_targets(source), ("pdf",))
        self.assertIn("Saved:", self.route("convert example to a pdf file"))
        self.assertTrue(source.exists())
        self.assertEqual(source.read_bytes(), b"")
        self.assertEqual(len(PdfReader(self.root / "example.pdf").pages), 1)
        self.assertIn("one blank PDF page", self.approve.call_args.args[0].plan)
        self.planner.understand.assert_not_called()

    def test_nonempty_extensionless_does_not_guess_type_or_approve(self):
        source = self.root / "example"
        source.write_bytes(b"not empty")
        self.assertEqual(supported_targets(source), ())
        reply = self.route("convert example to a pdf file")
        self.assertIn("no extension", reply)
        self.assertIn("actual format", reply)
        self.assertFalse((self.root / "example.pdf").exists())
        self.approve.assert_not_called()

    def test_empty_file_conversion_refuses_decline_change_and_overwrite(self):
        source, target = self.root / "source", self.root / "source.pdf"
        source.touch()
        self.assertIsNone(convert_file(source, target, request_user=lambda _: None))
        self.assertFalse(target.exists())
        def change(_):
            source.write_bytes(b"new contents")
            return "y"
        with self.assertRaises(PathDenied):
            convert_file(source, target, request_user=change)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(), b"new contents")
        source.write_bytes(b"")
        target.write_bytes(b"existing")
        with self.assertRaises(PathDenied):
            convert_file(source, target, request_user=self.approve)
        self.assertEqual(target.read_bytes(), b"existing")

    def test_unsupported_known_pair_suggests_only_actual_formats(self):
        source = self.root / "notes.txt"
        source.write_text("hello")
        reply = self.route("convert notes.txt to pdf")
        self.assertIn("Supported output formats for .txt: docx", reply)
        self.approve.assert_not_called()
        self.assertFalse((self.root / "notes.pdf").exists())
