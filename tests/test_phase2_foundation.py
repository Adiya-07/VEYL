"""Phase 2 foundation: named-folder creation and explicit tool groups."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from veyl.language import parse_file_intent, run_file_intent
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.registry import build_registry
from veyl.tools import FILESYSTEM_TOOLS, TOOL_REGISTRY


class CreationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "nexus_test"
        self.root.mkdir()
        self.sub = self.root / "backup"
        self.sub.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})

    def parse(self, text):
        return parse_file_intent(text, self.policy, self.root)

    def test_legacy_workspace_named_explicitly(self):
        self.assertEqual(self.parse("yo create test.txt in nexus_test folder"),
                         ("create_file", {"path": str(self.root / "test.txt")}))

    def test_existing_subfolder(self):
        self.assertEqual(self.parse("create a file called test.txt inside backup"),
                         ("create_file", {"path": str(self.sub / "test.txt")}))

    def test_absolute_destination(self):
        self.assertEqual(self.parse(f'create test.txt in "{self.sub}"'),
                         ("create_file", {"path": str(self.sub / "test.txt")}))

    def test_missing_folder(self):
        with self.assertRaises(PathDenied):
            self.parse("create test.txt in missing")

    def test_read_only_destination(self):
        self.policy.rules[str(self.sub)] = "read_only"
        with self.assertRaises(PathDenied):
            self.parse("create test.txt in backup")

    def test_blocked_destination(self):
        self.policy.rules[str(self.sub)] = "blocked"
        with self.assertRaises(PathDenied):
            self.parse("create test.txt in backup")

    def test_reject_traversal_and_bulk(self):
        for text in ("create ../test.txt in backup", "create test.txt in ../outside",
                     "create everything in backup"):
            with self.subTest(text=text), self.assertRaises(PathDenied):
                self.parse(text)

    def test_incomplete_creation_refused(self):
        for text in ("create folder in backup", "create file in backup",
                     "create directory in backup", "create a in backup",
                     "create notes in backup"):
            with self.subTest(text=text), self.assertRaises(PathDenied):
                self.parse(text)

    def test_explicit_extensionless_filename(self):
        self.assertEqual(self.parse("create a file called notes in backup"),
                         ("create_file", {"path": str(self.sub / "notes")}))

    def test_multiple_operations_not_fast_routed(self):
        self.assertIsNone(self.parse("create test.txt in backup and delete it"))

    def test_confirmation_and_no_overwrite(self):
        with patch("veyl.language.AccessPolicy.load", return_value=self.policy), \
             patch("veyl.language.DEFAULT_WORKSPACE", self.root), \
             patch("veyl.executor._log"), \
             patch("veyl.executor.confirm", return_value=False) as confirm:
            result = run_file_intent("yo create test.txt in nexus_test folder")
            self.assertIn("declined", result)
            confirm.assert_called_once()
            self.assertFalse((self.root / "test.txt").exists())
            (self.root / "test.txt").write_text("original")
            confirm.reset_mock()
            result = run_file_intent("yo create test.txt in nexus_test folder")
            self.assertIn("already exists", result)
            confirm.assert_not_called()
            self.assertEqual((self.root / "test.txt").read_text(), "original")

    def test_approved_creation(self):
        with patch("veyl.language.AccessPolicy.load", return_value=self.policy), \
             patch("veyl.language.DEFAULT_WORKSPACE", self.root), \
             patch("veyl.executor._log"), \
             patch("veyl.executor.confirm", return_value=True):
            result = run_file_intent("yo create test.txt in nexus_test folder")
            self.assertEqual(result, str(self.root / "test.txt"))
            self.assertEqual((self.root / "test.txt").read_bytes(), b"")


class RegistryTests(unittest.TestCase):
    def test_existing_tools_and_categories(self):
        self.assertEqual(set(FILESYSTEM_TOOLS), {name for name, entry in TOOL_REGISTRY.items() if entry["category"] == "filesystem"})
        for name in FILESYSTEM_TOOLS:
            entry = TOOL_REGISTRY[name]
            self.assertEqual(entry["category"], "filesystem")
            self.assertIs(entry["fn"], FILESYSTEM_TOOLS[name]["fn"])

    def test_duplicate_tool_rejected(self):
        with self.assertRaises(ValueError):
            build_registry(("filesystem", FILESYSTEM_TOOLS), ("other", FILESYSTEM_TOOLS))

    def test_incomplete_tool_rejected(self):
        with self.assertRaises(ValueError):
            build_registry(("other", {"broken": {}}))

    def test_duplicate_category_rejected(self):
        with self.assertRaises(ValueError):
            build_registry(("filesystem", {}), ("filesystem", {}))
