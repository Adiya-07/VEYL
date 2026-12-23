"""Real blank document creation, natural type requests and fail-closed publishing."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

from veyl.executor import execute_tool_call
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.tools import create_file
from veyl.language import parse_file_intent


class BlankCreationTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.backup = self.root / "backup"
        self.backup.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.enterContext(patch.object(AccessPolicy, "load", return_value=self.policy))
        for module in ("language", "semantic", "pdf_commands", "workflows", "conversion_commands"):
            self.enterContext(patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root))
        self.enterContext(patch("veyl.executor._log"))
        self.approve = Mock(return_value="y")
        self.execute = Mock(side_effect=lambda name, args: execute_tool_call(name, args, request_user=self.approve))
        self.context = SessionContext(self.execute)
        self.planner, self.apps, self.window_session = Mock(), Mock(), Mock()

    def route(self, text):
        contextual = self.context.handle(text)
        if contextual is not None:
            return contextual
        return route_request(text, planner=self.planner, context=self.context,
                             apps=self.apps, window_session=self.window_session,
                             read_command=Mock(), request_user=self.approve)

    def validate(self, path):
        self.assertGreater(path.stat().st_size, 0)
        if path.suffix == ".docx":
            document = Document(path)
            self.assertFalse(any(p.text for p in document.paragraphs))
        elif path.suffix == ".xlsx":
            book = load_workbook(path, read_only=True)
            try:
                self.assertEqual(len(book.sheetnames), 1)
                self.assertFalse(any(v is not None for row in book.active.iter_rows(values_only=True) for v in row))
            finally:
                book.close()
        elif path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), [])
        elif path.suffix == ".pdf":
            self.assertEqual(len(PdfReader(path).pages), 1)

    def test_existing_explicit_extensions_make_valid_readable_files(self):
        for ext in (".docx", ".xlsx", ".zip", ".pdf"):
            with self.subTest(ext=ext):
                path = self.root / ("blank" + ext)
                result = self.route(f"create a file called {path.name}")
                self.assertIn(path.name, result)
                self.validate(path)
        self.planner.understand.assert_not_called()

    def test_typed_requests_use_literal_name_with_requested_extension(self):
        for command, path in (
            ('could you make a Word document called "my notes"?', self.root / "my notes.docx"),
            ("create an Excel spreadsheet named budget in backup", self.backup / "budget.xlsx"),
            ("make a ZIP archive called empty", self.root / "empty.zip"),
            ("create a PDF file called form", self.root / "form.pdf"),
            ("create a text file called log in backup", self.backup / "log.txt"),
        ):
            with self.subTest(command=command):
                reply = self.route(command)
                self.assertIn(path.name, reply)
                if path.suffix == ".txt":
                    self.assertEqual(path.read_bytes(), b"")
                else:
                    self.validate(path)
        self.planner.understand.assert_not_called()

    def test_typed_extension_conflict_and_incomplete_request_never_infer(self):
        for command in ("create a Word document called wrong.pdf", "make an Excel spreadsheet called wrong.docx",
                        "create a text file", "create a Word document called everything",
                        "don't create a Word document named denied", "create a Word document containing hello"):
            with self.subTest(command=command):
                reply = self.route(command)
                self.assertTrue(reply)
        self.assertEqual(list(self.root.iterdir()), [self.backup])
        self.approve.assert_not_called()
        self.planner.understand.assert_not_called()

    def test_file_type_dialogue_accepts_office_and_zip_with_fresh_consent(self):
        for answer, extension in (("word", ".docx"), ("5", ".xlsx"), ("zip archive", ".zip")):
            name = extension[1:]
            self.assertIn("No file has been created", self.route(f"create a file called {name}"))
            self.assertFalse(self.approve.called)
            self.assertIn(name + extension, self.route(answer))
            self.validate(self.root / (name + extension))
            self.approve.assert_called_once()
            self.approve.reset_mock()

    def test_known_unsupported_binary_types_refused_before_approval(self):
        for ext in (".png", ".mp4", ".pptx", ".exe", ".doc"):
            path = self.root / ("invalid" + ext)
            reply = self.route(f"create a file called {path.name}")
            self.assertIn("No invalid placeholder", reply)
            self.assertFalse(path.exists())
            with self.assertRaises(PathDenied):
                create_file(str(path))
        self.approve.assert_not_called()

    def test_decline_collision_and_policy_revocation_preserve_original(self):
        path = self.root / "book.xlsx"
        self.approve.return_value = None
        self.assertIn("declined", self.route("create an Excel spreadsheet named book"))
        self.assertFalse(path.exists())
        path.write_bytes(b"existing")
        self.approve.reset_mock()
        self.assertIn("already exists", self.route("create a file called book.xlsx"))
        self.assertEqual(path.read_bytes(), b"existing")
        self.approve.assert_not_called()
        def revoke(_):
            self.policy.rules[str(self.backup)] = "blocked"
            return "y"
        self.approve.side_effect = revoke
        self.assertIn("restriction blocks", self.route("create a Word document named note in backup").lower())
        self.assertFalse((self.backup / "note.docx").exists())

    def test_generated_format_failure_never_publishes(self):
        with patch("veyl.blank_files._verify_blank", return_value=False):
            reply = self.route("create a file called report.docx")
        self.assertIn("verification", reply)
        self.assertFalse((self.root / "report.docx").exists())
        self.assertEqual(list(self.root.iterdir()), [self.backup])

    def test_workflow_typed_creation_and_unsupported_preflight(self):
        reply = self.route("create a Word document called report then rename it to final")
        self.assertIn("Review", reply)
        self.assertIn("blank Word document", reply)
        self.assertIn("report.docx", reply)
        self.execute.assert_not_called()
        self.assertIsNotNone(self.context.workflow)
        self.context.clear()
        reply = self.route("create a folder called temp then create invalid.png in temp")
        self.assertIn("No invalid placeholder", reply)
        self.assertIsNone(self.context.workflow)
        self.assertFalse((self.root / "temp").exists())

    def test_typed_path_is_grounded_without_guessing(self):
        self.assertEqual(parse_file_intent('create a word document named "named file" in backup', self.policy, self.root),
                         ("create_file", {"path": str(self.backup / "named file.docx")}))
        with self.assertRaises(PathDenied):
            parse_file_intent("create a Word document called x.pdf", self.policy, self.root)
