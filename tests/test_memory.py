"""Persistent memory, consent, permissions and low-overhead retrieval."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.executor import execute_tool_call
from veyl.memory import MAX_AGE, MAX_ALIASES, MAX_RECENT, MemoryStore
from veyl.path_policy import AccessPolicy, PathDenied, file_identity
from veyl.router import route_request
from veyl.session import SessionContext


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.database = self.root / "state" / "memory.sqlite3"
        self.clock = Mock(return_value=10000000)
        self.policy = AccessPolicy({str(self.workspace): "read_write"})
        for target, value in [
            ("veyl.path_policy.AccessPolicy.load", self.policy),
            ("veyl.path_policy.DEFAULT_WORKSPACE", self.workspace),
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
        self.planner = Mock()
        self.context = self.restart()

    def restart(self):
        return SessionContext(self.executor, memory=MemoryStore(self.database, clock=self.clock))

    def put(self, name, text="private content"):
        path = self.workspace / name
        path.write_text(text, encoding="utf-8")
        return path

    def route(self, text, context=None):
        context = self.context if context is None else context
        response = context.handle(text)
        if response is not None:
            return response
        return route_request(text, planner=self.planner, context=context,
                             apps=Mock(), window_session=Mock(), read_command=Mock())

    def enable(self):
        self.assertIn("enabled", self.route("memory on"))

    def test_default_off_creates_no_database_and_no_llm_request(self):
        source = self.put("report.txt")
        self.context.remember(source)
        self.assertFalse(self.database.exists())
        self.assertIn("off", self.route("memory status"))
        self.assertIn("off", self.route("remember it as report"))
        self.assertFalse(self.database.exists())
        self.planner.understand.assert_not_called()

    def test_explicit_consent_only_records_future_observations(self):
        old = self.put("old.txt")
        self.context.remember(old)
        self.enable()
        self.assertIn("No matching memory", self.route("recall last file"))
        self.context.remember(self.put("new.txt"))
        fresh = self.restart()
        self.assertIn("new.txt", self.route("recall last file", fresh))
        self.assertNotIn("old.txt", self.route("memory recent", fresh))

    def test_named_memory_survives_restart_without_implicit_selection(self):
        source = self.put("report.pdf")
        self.enable()
        self.context.remember(source)
        self.assertIn("Remembered college report", self.route("remember it as college report"))
        fresh = self.restart()
        with self.assertRaises(PathDenied):
            fresh.resolve()
        # Avoid whole-file hashing and model inference for stored metadata.
        with patch("veyl.session._fingerprint", side_effect=AssertionError("hashed file")):
            self.assertIn("Recalled", self.route("recall COLLEGE REPORT", fresh))
            self.assertEqual(fresh.resolve(), source)
        self.planner.understand.assert_not_called()
        self.executor.assert_not_called()

    def test_direct_filename_and_quoted_as_in_name(self):
        source = self.put("research as data.txt")
        self.enable()
        self.assertIn("Remembered project notes", self.route('remember "research as data.txt" as "project notes"'))
        self.assertEqual(self.context.memory.recall("project notes")[0], source)

    def test_duplicate_stems_require_exact_name(self):
        self.put("report.pdf")
        self.put("report.txt")
        self.enable()
        self.assertIn("Multiple matches", self.route("remember report as college report"))
        self.assertIn("No matching memory", self.route("recall college report"))
        self.assertIn("Remembered", self.route("remember report.pdf as college report"))

    def test_last_output_and_last_observed_file_are_distinct(self):
        self.enable()
        created = self.workspace / "draft.txt"
        self.context.execute("create_file", {"path": str(created)})
        other = self.put("report.pdf")
        self.clock.return_value += 1
        self.context.remember(other)
        fresh = self.restart()
        self.assertIn("draft.txt", self.route("recall last output", fresh))
        self.assertEqual(fresh.resolve(), created)
        self.assertIn("report.pdf", self.route("recall last file", fresh))
        self.assertEqual(fresh.resolve(), other)

    def test_failed_action_and_unselected_search_do_not_enter_memory(self):
        self.enable()
        self.confirm.return_value = "n"
        self.context.execute("create_file", {"path": str(self.workspace / "declined.txt")})
        self.put("a.txt")
        self.context.execute("search_files", {"directory": str(self.workspace), "pattern": "*.txt"})
        self.assertIn("No matching memory", self.route("recall last file"))

    def test_workflow_output_is_remembered(self):
        self.enable()
        self.assertIn("Review", self.route("create a file called draft.txt then rename it to final"))
        self.assertIn("2/2 steps", self.route("accept workflow"))
        fresh = self.restart()
        self.assertIn("final.txt", self.route("recall last output", fresh))
        self.assertEqual(fresh.resolve(), self.workspace / "final.txt")
        self.planner.understand.assert_not_called()

    def test_modified_file_refused_and_clears_old_reference(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        source.write_text("changed after memory")
        self.context.remember(self.put("other.txt"))
        self.assertIn("changed", self.route("recall report"))
        with self.assertRaises(PathDenied):
            self.context.resolve()

    def test_latest_stale_does_not_fallback_to_older(self):
        self.enable()
        self.context.remember(self.put("old.txt"))
        self.clock.return_value += 1
        newest = self.put("newest.txt")
        self.context.remember(newest)
        newest.unlink()
        self.assertIn("unavailable", self.route("recall last file"))
        self.assertIn("old.txt", self.route("memory recent"))

    def test_revoked_permission_hides_stale_path(self):
        source = self.put("secret.txt")
        self.enable()
        self.context.remember(source)
        self.route("remember it as private")
        self.policy.rules[str(source)] = "blocked"
        reply = self.route("recall private")
        self.assertIn("unavailable", reply)
        self.assertNotIn("secret.txt", reply)
        shown = self.route("show memory")
        self.assertIn("hidden", shown)
        self.assertNotIn("secret.txt", shown)

    def test_recall_does_not_grant_write_access(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        self.policy.rules[str(source)] = "read_only"
        self.assertIn("Recalled", self.route("recall report"))
        with self.assertRaises(PathDenied):
            self.context.resolve(write=True)
        self.confirm.assert_not_called()

    def test_alias_cannot_be_silently_overwritten(self):
        self.enable()
        first = self.put("one.txt")
        second = self.put("two.txt")
        self.context.remember(first)
        self.route("remember it as project")
        self.context.remember(second)
        self.assertIn("already exists", self.route("remember it as PROJECT"))
        self.assertEqual(self.context.memory.recall("project")[0], first)
        self.assertIn("removed", self.route("forget memory project"))
        self.assertIn("Remembered", self.route("remember it as project"))
        self.assertEqual(self.context.memory.recall("project")[0], second)

    def test_recent_limit_expiry_and_alias_retention(self):
        self.enable()
        source = self.put("permanent.txt")
        self.context.remember(source)
        self.route("remember it as permanent")
        for i in range(MAX_RECENT + 5):
            self.clock.return_value += 1
            self.context.remember(self.put(f"notes{i}.txt"))
        self.assertEqual(self.context.memory.status(), (True, 1, MAX_RECENT))
        self.assertEqual(len(self.context.memory.list_verified(recent=True)[0]), MAX_RECENT)
        self.clock.return_value += MAX_AGE + 1
        self.assertIn("No matching memory", self.route("recall last file"))
        self.assertEqual(self.context.memory.recall("permanent")[0], source)

    def test_latest_uses_observation_order_when_timestamps_tie(self):
        self.enable()
        self.context.remember(self.put("aaa.txt"))
        self.context.remember(self.put("zzz.txt"))
        self.assertIn("zzz.txt", self.route("recall last file"))

    def test_alias_limit_does_not_evict_existing_labels(self):
        self.enable()
        source = self.put("file.txt")
        self.context.remember(source)
        for i in range(MAX_ALIASES):
            self.context.memory.remember(f"label{i}", source, file_identity(source))
        self.assertIn("limit", self.route("remember it as excess"))
        self.assertEqual(self.context.memory.status()[1], MAX_ALIASES)

    def test_clear_retain_setting_and_off_removes_entries(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        self.assertIn("setting unchanged", self.route("clear memory"))
        self.assertTrue(self.context.memory.status()[0])
        self.assertIn("No matching memory", self.route("recall report"))
        self.context.remember(source)
        self.assertIn("disabled", self.route("memory off"))
        fresh = self.restart()
        self.assertEqual(fresh.memory.status(), (False, 0, 0))
        fresh.remember(source)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM entries").fetchone()[0], 0)
        self.assertTrue(source.exists())

    def test_clear_context_only_clears_session(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        self.route("clear context")
        with self.assertRaises(PathDenied):
            self.context.resolve()
        self.assertIn("Recalled", self.route("recall report"))

    def test_disabled_fast_path_rechecks_after_another_instance_enables(self):
        self.enable()
        self.route("memory off")
        source = self.put("sample.txt")
        identity = file_identity(source)
        store = self.context.memory
        self.assertFalse(store.record(source, identity))
        with patch.object(store, "_connection", side_effect=AssertionError("opened disabled database")):
            self.assertFalse(store.record(source, identity))
        # Change is committed by another frontend instance.
        self.restart().memory.enable()
        with patch("veyl.memory.monotonic", return_value=10**12):
            self.assertTrue(store.record(source, identity))

    def test_corrupted_store_is_refused_without_breaking_file_actions(self):
        self.database.parent.mkdir()
        self.database.write_bytes(b"not a database")
        self.assertIn("refused", self.route("memory on"))
        source = self.workspace / "created.txt"
        result = self.context.execute("create_file", {"path": str(source)})
        self.assertNotIn("error", result)
        self.assertTrue(source.exists())
        self.assertIsNotNone(self.context.memory_warning)

    def test_reject_tampered_identity_and_outside_path(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE entries SET identity=? WHERE kind='alias'", ('[0,0,0,0,0,0]',))
        self.assertIn("unavailable", self.route("recall report"))
        outside = self.root / "outside.txt"
        outside.write_text("outside")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE entries SET path=?,identity=? WHERE kind='alias'",
                       (str(outside), json.dumps(file_identity(outside))))
        self.assertIn("unavailable", self.route("recall report"))

    def test_store_link_rejected(self):
        self.database.parent.mkdir()
        target = self.root / "other.db"
        target.write_bytes(b"not a VEYL database")
        try:
            self.database.symlink_to(target)
        except (OSError, NotImplementedError):
            try:
                import os
                os.link(target, self.database)
            except (OSError, NotImplementedError):
                self.skipTest("No links available")
        self.assertIn("refused", self.route("memory on"))
        self.assertEqual(target.read_bytes(), b"not a VEYL database")

    def test_database_connections_released_after_operations(self):
        self.enable()
        source = self.put("report.txt")
        self.context.remember(source)
        self.route("remember it as report")
        self.route("recall report")
        self.route("show memory")
        self.route("memory status")
        # Windows refuses a rename while an unclosed SQLite handle owns the
        # database. The production store must release every connection.
        moved = self.database.with_name("moved.sqlite3")
        self.database.rename(moved)
        moved.rename(self.database)
        self.assertIn("Recalled", self.route("recall report"))

    def test_gui_memory_commands_and_cache_clearing(self):
        from veyl.window import VeylWindow
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = self.context
        gui.window_session, gui.apps, gui.planner = Mock(), Mock(), Mock()
        self.assertIn("enabled", gui.run("memory on"))
        self.context.remember(self.put("report.txt"))
        self.assertIn("Recalled", gui.run("recall last file"))
        self.assertIn("disabled", gui.run("memory off"))
        gui.planner.understand.assert_not_called()
        gui.planner.clear_understanding_cache.assert_called_once()

    def test_no_document_contents_or_prompts_in_database(self):
        self.enable()
        source = self.put("report.txt", "private arbitrary document contents 78221")
        self.context.remember(source)
        self.route("remember it as college report")
        data = self.database.read_bytes()
        self.assertNotIn(b"private arbitrary document contents 78221", data)
        self.assertNotIn(b"remember it as college report", data)
        self.assertIn(b"college report", data)


if __name__ == "__main__":
    unittest.main()
