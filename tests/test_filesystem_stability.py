"""Deterministic races at approval and staging boundaries, using temporary files."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from veyl.executor import execute_tool_call
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.recovery import recoverable_delete, restore_file, list_recovery
from veyl.tools import copy_file
from veyl.undo import undo_action


class FilesystemStabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.source = self.work / "original.txt"
        self.source.write_text("original")
        self.dest = self.work / "dest"
        self.dest.mkdir()
        self.policy = AccessPolicy({str(self.work): "read_write"})
        for mock in (
            patch.object(AccessPolicy, "load", return_value=self.policy),
            patch("veyl.executor._log"),
            patch("veyl.undo.UNDO_ROOT", self.root / "undo"),
            patch("veyl.recovery.RECOVERY_ROOT", self.root / "recovery"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def replace_directory(self, path):
        path.rename(path.with_name(path.name + "-old"))
        path.mkdir()

    def test_create_refuses_replaced_parent_after_approval(self):
        target = self.dest / "new.txt"
        def approve(_):
            self.replace_directory(self.dest)
            return "y"
        result = execute_tool_call("create_file", {"path": str(target)}, request_user=approve)
        self.assertIn("error", result)
        self.assertFalse(target.exists())

    def test_move_refuses_replaced_destination_after_approval(self):
        def approve(_):
            self.replace_directory(self.dest)
            return "y"
        result = execute_tool_call("move_file",
            {"source": str(self.source), "destination_folder": str(self.dest)}, request_user=approve)
        self.assertIn("error", result)
        self.assertEqual(self.source.read_text(), "original")
        self.assertFalse((self.dest / self.source.name).exists())

    def test_create_refuses_new_intermediate_directory_after_approval(self):
        target = self.dest / "missing" / "new"
        def approve(_):
            target.parent.mkdir()
            return "y"
        result = execute_tool_call("create_folder", {"path": str(target)}, request_user=approve)
        self.assertIn("error", result)
        self.assertFalse(target.exists())

    def test_copy_refuses_source_changed_during_staging(self):
        real_copy = shutil.copyfileobj
        def change(original, output):
            real_copy(original, output)
            self.source.write_text("changed during copy")
        with patch("veyl.tools.shutil.copyfileobj", side_effect=change):
            with self.assertRaises(PathDenied):
                copy_file(str(self.source), str(self.dest))
        self.assertEqual(self.source.read_text(), "changed during copy")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_recovery_refuses_source_changed_before_move(self):
        def change(source):
            source.write_text("changed before recovery")
        with self.assertRaises(PathDenied):
            recoverable_delete(str(self.source), before_move=change)
        self.assertEqual(self.source.read_text(), "changed before recovery")
        self.assertEqual(list_recovery(), [])

    def test_restore_refuses_parent_replaced_after_approval(self):
        target = self.dest / "old.txt"
        target.write_text("original")
        recoverable_delete(str(target))
        recovery_id = list_recovery()[0][0]
        def approve(_):
            self.replace_directory(self.dest)
            return "RESTORE"
        with self.assertRaises(PathDenied):
            restore_file(recovery_id, ask=approve, show=lambda _: None)
        self.assertFalse(target.exists())
        self.assertEqual(len(list_recovery()), 1)

    def test_move_undo_refuses_replaced_original_parent(self):
        original = self.dest / "undo-source.txt"
        original.write_text("original")
        result = execute_tool_call("move_file", {"source": str(original),
            "destination_folder": str(self.work)}, request_user=lambda _: "y")
        self.assertIn("undo_id", result)
        def approve(_):
            self.replace_directory(self.dest)
            return "UNDO"
        with self.assertRaises(PathDenied):
            undo_action(result["undo_id"], ask=approve, show=lambda _: None)
        self.assertFalse(original.exists())
        self.assertEqual((self.work / original.name).read_text(), "original")

    def test_create_allows_unrelated_folder_changes(self):
        target = self.dest / "new.txt"
        def approve(_):
            (self.dest / "unrelated.txt").write_text("other")
            return "y"
        result = execute_tool_call("create_file", {"path": str(target)}, request_user=approve)
        self.assertIn("result", result)
        self.assertTrue(target.is_file())

    def test_create_allows_missing_parents_when_unchanged(self):
        target = self.dest / "missing" / "new"
        result = execute_tool_call("create_folder", {"path": str(target)}, request_user=lambda _: "y")
        self.assertIn("result", result)
        self.assertTrue(target.is_dir())

    def test_copy_refuses_replaced_staging_file(self):
        def replace(source, staging):
            staging.rename(staging.with_name(staging.name + "-original"))
            staging.write_text("unrelated replacement")
        with patch("veyl.tools.shutil.copystat", side_effect=replace):
            with self.assertRaises(PathDenied):
                copy_file(str(self.source), str(self.dest))
        self.assertFalse((self.dest / self.source.name).exists())
        self.assertIn("unrelated replacement", [p.read_text() for p in self.dest.iterdir()])
