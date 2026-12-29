import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from veyl.permissions import (confirm, interactive_files, routine_files_enabled,
                              RiskTier, PermissionDenied)
from veyl.path_policy import AccessPolicy
from veyl.executor import execute_tool_call
from veyl.session import SessionContext
from veyl.creation_dialogue import start_document


class InteractiveFilesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, VEYL_CONFIRM_FILES="0"))
        self.ask = Mock(return_value=None)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.enterContext(patch.object(AccessPolicy, "load", return_value=self.policy))
        self.enterContext(patch("veyl.executor._log"))

    def test_automatic_only_in_frontend(self):
        run = interactive_files(confirm)
        for name in ("create_file", "create_folder", "move_file", "rename_file", "copy_file",
                     "convert_file", "pdf_rotate", "image_resize", "media_trim", "create_zip"):
            self.assertTrue(run(name, {}, RiskTier.REVERSIBLE_WRITE, request_user=self.ask))
        self.ask.assert_not_called()
        self.assertFalse(routine_files_enabled())
        self.assertFalse(confirm("create_file", {}, RiskTier.REVERSIBLE_WRITE, request_user=self.ask))
        with patch.dict(os.environ, VEYL_CONFIRM_FILES="1"):
            self.assertFalse(run("create_file", {}, RiskTier.REVERSIBLE_WRITE, request_user=self.ask))

    def test_protected_prompts_and_unknown_operations(self):
        run = interactive_files(confirm)
        for name, tier in (("delete_file", RiskTier.DESTRUCTIVE), ("replace_pdf", RiskTier.DESTRUCTIVE),
                           ("inspect_controls", RiskTier.SENSITIVE_READ), ("new_tool", RiskTier.REVERSIBLE_WRITE)):
            self.assertFalse(run(name, {}, tier, request_user=self.ask))
        self.assertEqual(self.ask.call_count, 4)
        with self.assertRaises(PermissionDenied):
            run("create_file", {}, RiskTier.BLOCKED, request_user=self.ask)
        self.assertFalse(routine_files_enabled())

    def test_real_create_preserves_existing_and_denies_blocked(self):
        run = interactive_files(execute_tool_call)
        target = self.root / "notes.txt"
        args = {"path": str(target)}
        self.assertIn("result", run("create_file", args, request_user=self.ask))
        target.write_text("keep")
        self.assertIn("error", run("create_file", args, request_user=self.ask))
        self.assertEqual(target.read_text(), "keep")
        self.policy.rules[str(self.root)] = "blocked"
        blocked = self.root / "new.txt"
        self.assertIn("error", run("create_file", {"path": str(blocked)}, request_user=self.ask))
        self.assertFalse(blocked.exists())
        self.ask.assert_not_called()

    def test_access_question_interrupts_draft_without_grant(self):
        ctx = SessionContext(self.ask)
        self.assertIn("type", start_document("Can you make me an assignment file?", ctx))
        with patch.object(Path, "home", return_value=self.root):
            folder = self.root / "Downloads"
            self.policy.rules[str(folder)] = "read_only"
            rules = self.policy.rules.copy()
            self.assertIn("read-only", ctx.handle("Can you access my Downloads?"))
            self.assertIsNone(ctx.language_dialogue)
            self.policy.rules[str(folder)] = "blocked"
            self.assertIn("cannot access", ctx.handle("Why can't you access my Downloads?"))
            self.policy.rules[str(folder)] = "read_only"
            self.assertEqual(self.policy.rules, rules)
        self.ask.assert_not_called()
