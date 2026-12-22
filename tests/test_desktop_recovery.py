"""GUI history/recovery parity uses real local state and explicit typed approval."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.executor import execute_tool_call
from veyl.path_policy import AccessPolicy
from veyl.permissions import RiskTier
from veyl.recovery import list_recovery, recoverable_delete
from veyl.session import SessionContext
from veyl.undo import list_undo
from veyl.window import VeylWindow
from veyl.router import route_request


class DesktopRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.work = root / "work"
        self.work.mkdir()
        self.file = self.work / "test.txt"
        self.file.write_bytes(b"contents")
        policy = AccessPolicy({str(self.work): "read_write"})
        self.enterContext(patch("veyl.executor.AccessPolicy.load", return_value=policy))
        self.enterContext(patch("veyl.executor._log"))
        self.enterContext(patch("veyl.recovery.RECOVERY_ROOT", root / "recovery"))
        self.enterContext(patch("veyl.undo.UNDO_ROOT", root / "undo"))
        self.gui = VeylWindow.__new__(VeylWindow)
        self.gui.context = SessionContext(Mock())
        self.gui.apps, self.gui.window_session, self.gui.planner = Mock(), Mock(), Mock()
        self.gui.confirm = Mock(return_value=None)

    def delete(self):
        recoverable_delete(str(self.file))
        return list_recovery()[0][0]

    def test_read_views_return_real_local_data_no_approval_or_model(self):
        recovery_id = self.delete()
        self.assertIn(recovery_id, self.gui.run("recycle bin"))
        self.assertIn(recovery_id, self.gui.run("lemme see what i deleted"))
        self.assertIn(repr(str(self.work)), self.gui.run("show permissions"))
        self.assertIn("No undo history", self.gui.run("undo list"))
        self.assertIn("7 days", self.gui.run("retention"))
        self.gui.confirm.assert_not_called()
        self.gui.planner.understand.assert_not_called()
        self.gui.context.executor.assert_not_called()

    def test_restore_type_required_and_retained_backup(self):
        recovery_id = self.delete()
        for response in (None, "y", "restore", True):
            self.gui.confirm.return_value = response
            self.assertIn("Restore cancelled", self.gui.run(f"restore {recovery_id}"))
            self.assertFalse(self.file.exists())
        request = self.gui.confirm.call_args.args[0]
        self.assertEqual(request.tier, RiskTier.DESTRUCTIVE)
        self.assertIn(str(self.file.name), request.plan)
        self.assertIn(recovery_id, request.plan)
        self.assertIn("RESTORE", request.prompt)
        self.gui.confirm.return_value = "RESTORE"
        self.assertIn("Recovery backup retained", self.gui.run(f"restore {recovery_id}"))
        self.assertEqual(self.file.read_bytes(), b"contents")
        self.assertEqual(len(list_recovery()), 1)
        self.gui.planner.understand.assert_not_called()

    def test_undo_by_id_rechecks_and_requires_typed_token(self):
        result = execute_tool_call("rename_file", {"source": str(self.file), "new_name": "new.txt"},
                                   request_user=lambda _: "y")
        undo_id = result["undo_id"]
        renamed = self.work / "new.txt"
        self.assertIn(undo_id, self.gui.run("show undo history"))
        self.gui.confirm.return_value = "y"
        self.assertIn("Undo cancelled", self.gui.run(f"undo {undo_id}"))
        self.assertTrue(renamed.exists())
        self.gui.confirm.return_value = "UNDO"
        self.assertIn("Moved back", self.gui.run(f"undo {undo_id}"))
        self.assertEqual(self.file.read_bytes(), b"contents")
        self.assertFalse(renamed.exists())
        self.assertEqual(list_undo()[0]["state"], "done")

    def test_mutable_commands_not_available_to_read_only_router(self):
        recovery_id = self.delete()
        for text in (f"restore {recovery_id}", f"undo {recovery_id}", "empty bin", "retention 1"):
            with self.assertRaisesRegex(ValueError, "read-only"):
                self.gui.read_view(text)
        route_request(f"restore {recovery_id}", planner=self.gui.planner,
                      context=self.gui.context, apps=self.gui.apps,
                      window_session=self.gui.window_session, read_command=self.gui.read_view,
                      request_user=self.gui.confirm, allow_model=False)
        self.assertFalse(self.file.exists())
        self.gui.confirm.assert_not_called()

    def test_terminal_only_and_negated_changes_cannot_fall_into_model(self):
        recovery_id = self.delete()
        for text in ("empty bin", "retention 1", f"keep {recovery_id}",
                     f"unkeep {recovery_id}", f"allow access to {self.work}"):
            self.assertIn("No action taken", self.gui.run(text))
        self.assertIn("No action taken", self.gui.run(f"don't restore {recovery_id}"))
        self.assertFalse(self.file.exists())
        self.assertEqual(len(list_recovery()), 1)
        self.gui.confirm.assert_not_called()
        self.gui.planner.understand.assert_not_called()
