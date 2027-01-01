import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from tempfile import TemporaryDirectory
from veyl.creation_dialogue import start_document
from veyl.permission_commands import handle_permission
from veyl.language import normalize_read_command
from veyl.session import SessionContext


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path.home())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.enterContext(patch("veyl.language.DEFAULT_WORKSPACE", self.root))
        self.policy = self.enterContext(patch("veyl.path_policy.AccessPolicy.load")).return_value
        self.policy.check.side_effect = lambda path, **kw: Path(path)
        self.execute = Mock(return_value={"result": "created"})
        self.ctx = SessionContext(self.execute)

    def test_collect_type_correct_then_name(self):
        self.assertIn("type", start_document("Bro, I need a file for my assignment", self.ctx))
        self.assertIn("docx", self.ctx.handle("Word would be nice"))
        self.assertIn("pdf", self.ctx.handle("Actually, make it a PDF"))
        self.execute.assert_not_called()
        self.assertEqual(self.ctx.handle("Something like AI assignment"), "created")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "AI assignment.pdf")})

    def test_name_first(self):
        start_document("I need a new file named assignment", self.ctx)
        self.ctx.handle("Word would be nice")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "assignment.docx")})

    def test_cancel_and_conflicting_suffix(self):
        start_document("Let's start a new Word document", self.ctx)
        self.assertIn("conflicts", self.ctx.handle("notes.pdf"))
        self.ctx.handle("never mind")
        self.assertIsNone(self.ctx.language_dialogue)
        self.execute.assert_not_called()

    def test_permission_question_is_read_only(self):
        self.assertEqual(normalize_read_command("What folders can you access?"), "permissions")
        self.assertFalse(handle_permission("Can you access my Downloads?", ask=Mock(), show=Mock()))
        self.policy.changed.assert_not_called()

    def test_permission_change_requires_typed_confirmation(self):
        folder = self.root / "Downloads"
        folder.mkdir()
        self.policy.preview_change.return_value = folder
        with patch.object(Path, "home", return_value=self.root):
            for answer in ("yes", "CONFIRM"):
                ask = Mock(side_effect=["only for reading", answer])
                self.assertTrue(handle_permission("You can access my Downloads", ask=ask, show=Mock()))
                if answer == "yes":
                    self.policy.changed.assert_not_called()
            self.policy.changed.assert_called_once_with(folder, "read_only")
