"""Multi-step planning: real files, typed results, safety and cancellation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.executor import execute_tool_call
from veyl.path_policy import AccessPolicy
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.workflows import offer_workflow, split_workflow


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.policy = AccessPolicy({str(self.workspace): "read_write"})
        for target, value in [
            ("veyl.path_policy.AccessPolicy.load", self.policy),
            ("veyl.workflows.DEFAULT_WORKSPACE", self.workspace),
            ("veyl.executor.LOG_PATH", self.root / "history.jsonl"),
            ("veyl.undo.UNDO_ROOT", self.root / "undo"),
            ("veyl.workflow_recovery.JOURNAL_ROOT", self.root / "workflows"),
            ("veyl.recovery.RECOVERY_ROOT", self.root / "recovery"),
        ]:
            patcher = patch(target, return_value=value) if target.endswith(".load") else patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.confirm = Mock(return_value="y")
        self.executor = Mock(side_effect=lambda name, args: execute_tool_call(name, args, request_user=self.confirm))
        self.context = SessionContext(self.executor)
        self.planner = Mock()

    def put(self, name, contents="test data"):
        path = self.workspace / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(contents, encoding="utf-8")
        return path

    def route(self, text):
        reply = self.context.handle(text)
        if reply is not None:
            return reply
        return route_request(text, planner=self.planner, context=self.context,
                             apps=Mock(), window_session=Mock(), read_command=Mock())

    def accept(self):
        return self.route("accept workflow")

    def test_rollback_copy_rename_folder_after_restart(self):
        from veyl.recovery import list_recovery
        from veyl.undo import list_undo
        original = self.put("report.txt")
        self.route("create a folder called Backup, then copy report into it, then rename it to final")
        self.assertIn("3/3 steps", self.accept())
        self.context = SessionContext(self.executor)
        self.assertIn("completed", self.route("workflow history"))
        preview = self.route("undo last workflow")
        self.assertIn("Review rollback", preview)
        self.assertTrue((self.workspace / "Backup/final.txt").is_file())
        self.assertIn("Review rollback", self.route("yes"))
        self.assertIn("3 change(s) reversed", self.route("confirm rollback"))
        self.assertEqual(original.read_text(), "test data")
        self.assertFalse((self.workspace / "Backup").exists())
        self.assertEqual(len(list_recovery()), 1)
        self.assertEqual({record["state"] for record in list_undo()}, {"done"})
        self.assertIn("rolled_back", self.route("workflow history"))
        self.assertIn("refused", self.route("rollback last workflow"))
        self.planner.understand.assert_not_called()

    def test_rollback_created_file_moved_and_folder(self):
        self.route("create a folder called Drafts then create notes.txt in Drafts then move it to work")
        self.assertIn("3/3 steps", self.accept())
        self.assertIn("Review rollback", self.route("rollback last workflow"))
        self.assertIn("3 change(s) reversed", self.route("confirm rollback"))
        self.assertFalse((self.workspace / "notes.txt").exists())
        self.assertFalse((self.workspace / "Drafts").exists())

    def test_rollback_pdf_exports_does_not_delete_original(self):
        from pypdf import PdfWriter
        source = self.workspace / "original.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(str(source))
        self.route("find original then rotate page 1 of it by 90 degrees save as turned.pdf")
        self.assertIn("2/2 steps", self.accept())
        self.route("rollback last workflow")
        self.assertIn("1 change(s) reversed", self.route("confirm rollback"))
        self.assertTrue(source.is_file())
        self.assertFalse((self.workspace / "turned.pdf").exists())

    def test_rollback_declined_workflow_verified_prefix(self):
        self.put("report.txt")
        self.confirm.side_effect = ["y", "n"]
        self.route("create a folder called Backup then copy report into it")
        self.assertIn("Workflow ID:", self.accept())
        self.assertIn("stopped", self.route("workflow history"))
        self.route("rollback last workflow")
        self.assertIn("1 change(s) reversed", self.route("confirm rollback"))
        self.assertFalse((self.workspace / "Backup").exists())

    def test_unverified_step_refuses_rollback_of_prefix(self):
        self.route("create a folder called Backup then create notes.txt in Backup")
        def fail_after_first(name, args):
            if name == "create_file":
                raise OSError("unknown failure")
            return execute_tool_call(name, args, request_user=self.confirm)
        self.executor.side_effect = fail_after_first
        self.assertIn("stopped at step 2", self.accept())
        self.assertIn("uncertain", self.route("workflow history"))
        self.assertIn("refused", self.route("rollback last workflow"))
        self.assertTrue((self.workspace / "Backup").is_dir())

    def test_rollback_refuses_changed_file_after_review_without_hashing(self):
        self.route("create a file called draft.txt then rename it to final")
        self.accept()
        with patch("veyl.undo._fingerprint", side_effect=AssertionError("unexpected hash")):
            self.assertIn("completed", self.route("workflow history"))
            self.assertIn("Review rollback", self.route("rollback last workflow"))
            self.put("final.txt", "user edit")
            self.assertIn("File changed", self.route("confirm rollback"))
        self.assertEqual((self.workspace / "final.txt").read_text(), "user edit")
        self.assertFalse((self.workspace / "draft.txt").exists())

    def test_recovery_rechecks_identity_after_writing_recycle_metadata(self):
        from veyl.recovery import recoverable_delete
        self.route("create a file called draft.txt then create a file called notes.txt")
        self.accept()
        self.route("rollback last workflow")
        def race(path, *, before_move):
            def edit_then_check(source):
                source.write_text("new contents", encoding="utf-8")
                before_move(source)
            return recoverable_delete(path, before_move=edit_then_check)
        with patch("veyl.workflow_recovery.recoverable_delete", side_effect=race):
            self.assertIn("Output changed before recovery", self.route("confirm rollback"))
        self.assertEqual((self.workspace / "notes.txt").read_text(), "new contents")
        self.assertTrue((self.workspace / "draft.txt").exists())
        self.assertIn("uncertain", self.route("workflow history"))

    def test_last_workflow_is_not_an_older_recently_updated_journal(self):
        from veyl.workflow_recovery import history
        self.route("create a file called a.txt then create a file called b.txt")
        self.accept()
        first = history()[0]["id"]
        self.route("create a file called c.txt then create a file called d.txt")
        self.accept()
        second = history()[0]["id"]
        self.route("rollback workflow " + first)
        self.assertIn("2 change(s) reversed", self.route("confirm rollback"))
        self.assertIn(second, self.route("rollback last workflow"))
        self.assertIn("2 change(s) reversed", self.route("confirm rollback"))

    def test_rollback_refuses_original_path_collision(self):
        self.put("report.txt")
        self.route("find report then rename it to final")
        self.accept()
        self.route("rollback last workflow")
        self.put("report.txt", "new original")
        self.assertIn("occupied", self.route("confirm rollback"))
        self.assertEqual((self.workspace / "report.txt").read_text(), "new original")
        self.assertTrue((self.workspace / "final.txt").exists())

    def test_rollback_stops_at_nonempty_folder_and_can_resume(self):
        self.route("create a folder called Backup then create notes.txt in Backup")
        self.accept()
        self.put("Backup/unrelated.txt", "keep me")
        self.route("rollback last workflow")
        self.assertIn("not empty", self.route("confirm rollback"))
        self.assertFalse((self.workspace / "Backup/notes.txt").exists())
        self.assertEqual((self.workspace / "Backup/unrelated.txt").read_text(), "keep me")
        (self.workspace / "Backup/unrelated.txt").unlink()
        self.route("rollback last workflow")
        self.assertIn("1 change(s) reversed", self.route("confirm rollback"))
        self.assertFalse((self.workspace / "Backup").exists())

    def test_rollback_requires_specific_fresh_confirmation(self):
        self.route("create a file called draft.txt then rename it to final")
        self.accept()
        self.route("rollback last workflow")
        self.assertIn("cancelled", self.route("cancel"))
        self.assertIn("No rollback", self.route("confirm rollback"))
        self.route("rollback last workflow")
        with patch("veyl.workflow_recovery.monotonic", return_value=float("inf")):
            self.assertIn("expired", self.route("confirm rollback"))
        self.assertTrue((self.workspace / "final.txt").exists())

    def test_rollback_policy_revoked_after_review(self):
        self.route("create a file called draft.txt then rename it to final")
        self.accept()
        self.route("rollback last workflow")
        self.policy.rules[str(self.workspace)] = "read_only"
        self.assertIn("Rollback stopped", self.route("confirm rollback"))
        self.assertTrue((self.workspace / "final.txt").exists())

    def test_read_only_workflow_does_not_create_journal(self):
        self.put("report.txt")
        self.route("find report then list directory work")
        self.assertIn("2/2 steps", self.accept())
        self.assertFalse((self.root / "workflows").exists())

    def test_journal_write_failure_prevents_mutations(self):
        self.route("create a file called draft.txt then rename it to final")
        with patch("veyl.workflow_recovery._save", side_effect=OSError("disk unavailable")):
            self.assertIn("No steps ran", self.accept())
        self.executor.assert_not_called()
        self.assertFalse((self.workspace / "draft.txt").exists())

    def test_interrupted_journal_is_not_automatically_reversed(self):
        from veyl.workflow_recovery import history, _save
        self.route("create a file called draft.txt then rename it to final")
        self.accept()
        record = history()[0]
        record["state"] = "rolling_back"
        record["steps"][-1]["state"] = "pending"
        _save(record)
        self.context = SessionContext(self.executor)
        self.assertIn("refused", self.route("rollback last workflow"))
        self.assertTrue((self.workspace / "final.txt").exists())

    def test_journal_uses_existing_output_fingerprint(self):
        from veyl.session import _fingerprint
        self.route("create a file called draft.txt then create a file called notes.txt")
        with patch("veyl.session._fingerprint", wraps=_fingerprint) as existing, \
                patch("veyl.undo._fingerprint", side_effect=AssertionError("extra hash")):
            self.assertIn("2/2 steps", self.accept())
            self.assertEqual(existing.call_count, 2)
        self.planner.understand.assert_not_called()

    def test_sequence_preview_and_real_files(self):
        source = self.put("report.txt")
        preview = self.route("create a folder called Backup, then copy report into it, then rename it to final")
        self.assertIn("Review this workflow", preview)
        self.assertIn(str(self.workspace / "Backup/final.txt"), preview)
        self.assertFalse((self.workspace / "Backup").exists())
        self.executor.assert_not_called()
        self.confirm.assert_not_called()
        self.planner.understand.assert_not_called()
        report = self.accept()
        self.assertIn("3/3 steps", report)
        self.assertEqual((self.workspace / "Backup/final.txt").read_text(), "test data")
        self.assertTrue(source.exists())
        self.assertEqual(self.confirm.call_count, 3)
        self.assertEqual(self.context.resolve(), self.workspace / "Backup/final.txt")
        self.assertIn("Undo ID:", report)

    def test_create_folder_then_file_then_move(self):
        preview = self.route("create a folder called Drafts and then create notes.txt in Drafts then move it to work")
        self.assertIn("Review this workflow", preview)
        self.assertIn("3/3 steps", self.accept())
        self.assertTrue((self.workspace / "notes.txt").is_file())
        self.assertFalse((self.workspace / "Drafts/notes.txt").exists())

    def test_locate_rename_and_copy(self):
        source = self.put("report.pdf")
        self.route("find report then rename it to final then copy it to work")
        # Copy to the same directory would overwrite its own source. Plan
        # must fail before any action, including the initial rename.
        self.assertIsNone(self.context.workflow)
        self.executor.assert_not_called()
        self.assertTrue(source.exists())
        (self.workspace / "backup").mkdir()
        self.assertIn("Review", self.route("find report then rename it to final then copy it to backup"))
        self.assertIn("3/3 steps", self.accept())
        self.assertTrue((self.workspace / "final.pdf").is_file())
        self.assertTrue((self.workspace / "backup/final.pdf").is_file())
        self.assertFalse(source.exists())

    def test_refer_to_previous_output_by_exact_name(self):
        self.assertIn("Review", self.route("create a file called notes.txt then rename notes.txt to draft"))
        self.assertIn("2/2 steps", self.accept())
        self.assertTrue((self.workspace / "draft.txt").is_file())

    def test_pdf_create_rotate_and_count(self):
        from pypdf import PdfReader
        self.assertIn("Review", self.route("create a PDF called form with 3 blank pages then rotate page 2 of it by 90 degrees save as turned.pdf then how many pages are in it"))
        report = self.accept()
        self.assertIn("3/3 steps", report)
        self.assertEqual(len(PdfReader(self.workspace / "form.pdf").pages), 3)
        pages = PdfReader(self.workspace / "turned.pdf").pages
        self.assertEqual(len(pages), 3)
        self.assertEqual(pages[1].rotation, 90)
        self.assertEqual(self.confirm.call_count, 2)

    def test_model_paraphrase_is_grounded_and_previewed(self):
        self.put("report.txt")
        self.planner.understand.return_value = json.dumps({
            "intent": "rename", "evidence": "new name",
            "slots": {"source": "report", "name": "final"}})
        preview = self.route("report needs a new name final then list directory work")
        self.assertIn("Review", preview)
        # The source is still unchanged at review time.
        self.executor.assert_not_called()
        self.planner.understand.assert_called_once_with("report needs a new name final")
        self.assertIn("2/2 steps", self.accept())
        self.assertTrue((self.workspace / "final.txt").is_file())

    def test_model_invented_file_is_rejected(self):
        self.put("report.txt")
        self.planner.understand.return_value = json.dumps({
            "intent": "rename", "evidence": "new name",
            "slots": {"source": "report", "name": "invented"}})
        response = self.route("report needs a new name final then list directory work")
        self.assertIn("No changes made", response)
        self.executor.assert_not_called()

    def test_duplicate_stem_requires_exact_name_before_running(self):
        self.put("report.txt")
        self.put("report.pdf")
        response = self.route("create a folder called Backup then copy report into it")
        self.assertIn("Multiple matches", response)
        self.assertIn("report.txt", response)
        self.assertFalse((self.workspace / "Backup").exists())
        self.executor.assert_not_called()

    def test_later_collision_prevents_entire_workflow(self):
        self.put("report.txt")
        self.put("backup/report.txt")
        response = self.route("create a folder called Another then copy report.txt to backup")
        self.assertIn("No changes made", response)
        self.executor.assert_not_called()
        self.assertFalse((self.workspace / "Another").exists())

    def test_decline_stops_subsequent_steps_with_partial_report(self):
        self.put("report.txt")
        self.confirm.side_effect = ["y", "n"]
        self.route("create a folder called Backup then copy report into it then rename it to final")
        response = self.accept()
        self.assertIn("stopped at step 2/3", response)
        self.assertIn("1 earlier step(s) verified", response)
        self.assertTrue((self.workspace / "Backup").is_dir())
        self.assertFalse((self.workspace / "Backup/report.txt").exists())
        self.assertEqual(self.executor.call_count, 2)

    def test_changed_later_source_stops_before_first_step(self):
        source = self.put("report.txt")
        self.route("create a folder called Backup then copy report into it")
        source.write_text("changed since preview")
        self.assertIn("stopped before step 1", self.accept())
        self.executor.assert_not_called()

    def test_policy_change_before_accept_stops_entire_workflow(self):
        source = self.put("report.txt")
        self.route("create a folder called Backup then rename report to final")
        self.policy.rules[str(source)] = "read_only"
        self.assertIn("stopped before step 1", self.accept())
        self.executor.assert_not_called()

    def test_change_during_confirmation_rejected_by_executor_guard(self):
        source = self.put("report.txt")
        self.route("create a folder called Backup then copy report into it then rename it to final")
        def reply(request):
            if request.action == "copy_file":
                source.write_text("changed during confirmation", encoding="utf-8")
            return "y"
        self.confirm.side_effect = reply
        response = self.accept()
        self.assertIn("stopped at step 2/3", response)
        self.assertFalse((self.workspace / "Backup/report.txt").exists())
        self.assertEqual(self.executor.call_count, 2)

    def test_unverified_executor_output_stops_later_steps(self):
        self.route("create a folder called Backup then create notes.txt in Backup")
        self.executor.side_effect = None
        self.executor.return_value = {"result": "looks like success"}
        response = self.accept()
        self.assertIn("did not verify", response)
        self.executor.assert_called_once()

    def test_output_replaced_after_executor_returns_stops_workflow(self):
        self.route("create a file called draft.txt then rename it to final")
        def replace(name, args):
            outcome = execute_tool_call(name, args, request_user=self.confirm)
            if name == "create_file":
                path = self.workspace / "draft.txt"
                path.write_text("external change", encoding="utf-8")
            return outcome
        self.executor.side_effect = replace
        self.assertIn("output changed", self.accept())
        self.assertFalse((self.workspace / "final.txt").exists())
        self.executor.assert_called_once()

    def test_cancel_expired_and_new_request_clear_preview(self):
        command = "create a folder called Backup then create notes.txt in Backup"
        self.route(command)
        self.assertIn("cancelled", self.route("cancel"))
        self.route(command)
        with patch("veyl.workflows.monotonic", return_value=10**12):
            self.assertIn("expired", self.accept())
        self.route(command)
        self.assertIn("Review", self.route("yes"))
        self.assertIn("Session context cleared", self.route("clear context"))
        self.executor.assert_not_called()
        self.assertIsNone(self.context.workflow)

    def test_unsupported_negated_bare_question_and_bulk_no_partial_execution(self):
        for text in ("create a folder called Backup then delete report.txt",
                     "create a folder called Backup then open chrome",
                     "create a folder called Backup then move all PDFs into it",
                     "create a folder called Backup then don't copy report into it",
                     "create a folder called Backup then copy report into it?",
                     "create a folder called Backup then if report exists copy it",
                     "create a folder called Backup then copy report into it then"):
            with self.subTest(text=text):
                self.route(text)
                self.assertIsNone(self.context.workflow)
                self.executor.assert_not_called()
                self.assertFalse((self.workspace / "Backup").exists())

    def test_sequence_limit_and_quoted_connectors(self):
        self.assertIsNone(split_workflow('rename "research and then review.txt" to final'))
        self.assertEqual(split_workflow('create a file called "research and then review.txt" then rename it to final'),
                         ('create a file called "research and then review.txt"', 'rename it to final'))
        self.assertIn("two to twelve", self.route(" then ".join(["create a folder called B"] * 13)))
        self.executor.assert_not_called()

    def test_missing_parent_and_blocked_destination_preflight(self):
        self.put("report.txt")
        response = self.route("create a folder called Backup then move report to nonexistent")
        self.assertIn("Expected folder", response)
        self.policy.rules[str(self.workspace / "Blocked")] = "blocked"
        self.assertIn("blocks", self.route("create a folder called Backup then create a folder called Blocked"))
        self.executor.assert_not_called()

    def test_polite_request_and_folder_reference(self):
        self.put("report.txt")
        self.assertIn("Review", self.route("Could you create a folder called Backup and copy report into it?"))
        self.assertIn("2/2 steps", self.accept())

    def test_preexisting_reference_is_verified(self):
        source = self.put("report.txt")
        self.context.remember(source)
        (self.workspace / "backup").mkdir()
        self.assertIn("Review", self.route("rename it to final then copy it to backup"))
        self.assertIn("2/2 steps", self.accept())
        self.assertTrue((self.workspace / "backup/final.txt").exists())

    def test_pdf_edit_needs_explicit_output(self):
        self.assertIn("save as", self.route("create a PDF called plan then rotate page 1 of it by 90 degrees"))
        self.executor.assert_not_called()

    def test_reentrant_workflow_requests_blocked(self):
        self.route("create a folder called Backup then create notes.txt in Backup")
        def reply(_):
            self.assertIn("already running", self.route("create different.txt"))
            return "y"
        self.confirm.side_effect = reply
        self.assertIn("2/2 steps", self.accept())
        self.assertFalse((self.workspace / "different.txt").exists())


if __name__ == "__main__":
    unittest.main()
