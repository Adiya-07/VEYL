from datetime import datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from zipfile import ZipFile

from pypdf import PdfReader, PdfWriter

from veyl.conversation import engine
from veyl.discovery import discover
from veyl.discovery_commands import parse_discovery, render_query
from veyl.path_policy import AccessPolicy
from veyl.permissions import interactive_files
from veyl.router import route_request
from veyl.session import SessionContext


class FileConversations(TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.root = base / "work"
        self.root.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.enterContext(patch.object(AccessPolicy, "load", return_value=self.policy))
        for module in ("followups", "language", "semantic", "discovery_commands", "workflows"):
            self.enterContext(patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root))
        for name, folder in (("undo.UNDO_ROOT", "undo"), ("workflow_recovery.JOURNAL_ROOT", "journal"),
                             ("recovery.RECOVERY_ROOT", "trash"), ("executor.LOG_PATH", "history.jsonl")):
            self.enterContext(patch("veyl." + name, base / folder))
        self.enterContext(patch.dict(os.environ, VEYL_CONFIRM_FILES="0", VEYL_SEMANTIC="off"))
        self.ctx = SessionContext()
        self.planner = Mock()
        self.addCleanup(self.planner.understand.assert_not_called)

    @interactive_files
    def say(self, text):
        result = self.ctx.handle(text, show=lambda _: None)
        if result is not None:
            return result
        return route_request(text, context=self.ctx, planner=self.planner, apps=Mock(),
                             window_session=Mock(), read_command=Mock(), request_user=Mock(return_value=None))

    def put(self, name):
        path = self.root / name
        path.write_text("original")
        return path

    def pdf(self):
        path = self.root / "test.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=600, height=800)
        writer.add_blank_page(width=600, height=800)
        with path.open("wb") as stream:
            writer.write(stream)
        self.ctx.remember(path)
        return path

    def test_copy_move_undo_identity(self):
        path = self.put("essay.txt")
        self.ctx.remember(path)
        for name in ("Backup", "College"):
            (self.root / name).mkdir()
        self.say("put a copy of it in Backup")
        self.assertEqual(self.ctx.resolve(), self.root / "Backup" / path.name)
        self.say("move the copy to College")
        self.assertEqual(self.ctx.resolve(), self.root / "College" / path.name)
        self.assertIn("latest", self.say("undo the copy"))
        self.say("undo the move")
        self.assertEqual(self.ctx.resolve(), self.root / "Backup" / path.name)
        self.assertEqual(path.read_text(), "original")
        self.assertFalse((self.root / "College" / path.name).exists())

    def test_copy_reference_needs_verified_copy(self):
        self.ctx.remember(self.put("essay.txt"))
        self.assertIn("Which copy", self.say("move the copy to Backup"))
        self.assertFalse((self.root / "Backup").exists())

    def test_creation_date_is_not_modification_date(self):
        now = datetime.now()
        path = self.put("AI_assignment.txt")
        query = parse_discovery("Find that assignment I created yesterday.")
        self.assertEqual(parse_discovery(render_query(query)), query)
        with patch("veyl.discovery.creation_time", return_value=(now - timedelta(days=1)).timestamp()):
            results = discover(query, self.policy, self.root, now=now)
            self.assertEqual([hit.path for hit in results.hits], [path])
            self.assertIn("created", results.describe())
        with patch("veyl.discovery.creation_time", return_value=None):
            self.assertIn("unavailable", self.say("Find that assignment I created yesterday"))
            self.assertFalse(self.ctx.selection)

    def test_heading_preserves_source_and_second_page(self):
        source = self.pdf()
        original = source.read_bytes()
        self.assertIn("heading", self.say("Add a heading to that PDF."))
        self.say("Linear Algebra")
        self.assertEqual(source.read_bytes(), original)
        self.assertNotEqual(source, self.ctx.resolve())
        with self.ctx.resolve().open("rb") as stream:
            pages = PdfReader(stream).pages
            self.assertIn("Linear Algebra", pages[0].extract_text())
            self.assertEqual(pages[0].mediabox.height, 840)
            self.assertEqual(pages[1].mediabox.height, 800)
            self.assertNotIn("Linear Algebra", pages[1].extract_text())

    def test_heading_decline_and_stale_source(self):
        path = self.pdf()
        self.say("add a heading to it")
        self.say("cancel")
        self.say("add a heading to it")
        path.write_bytes(b"changed")
        self.assertIn("changed", self.say("Title"))
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_move_and_archive_rollback(self):
        sources = [self.put("assignment_1.txt"), self.put("AI Assignment.txt")]
        other = self.put("reassignment.txt")
        self.assertIn("folder", self.say("Create a folder, move my assignments there and zip it."))
        preview = self.say("College")
        self.assertIn("accept workflow", preview)
        self.assertNotIn("reassignment", preview)
        self.assertFalse((self.root / "College").exists())
        self.assertIn("4/4", self.say("accept workflow"))
        with ZipFile(self.root / "College.zip") as archive:
            self.assertEqual(set(archive.namelist()), {s.name for s in sources})
        self.assertTrue(other.exists())
        self.assertIn("confirm rollback", self.say("rollback last workflow"))
        self.assertIn("rolled back", self.say("confirm rollback"))
        self.assertEqual(set(self.root.iterdir()), {*sources, other})

    def test_stale_archive_request_and_existing_destination(self):
        source = self.put("assignment.txt")
        request = "create a folder called Study, move my assignments there and zip it"
        self.assertIn("accept workflow", self.say(request))
        source.write_text("new contents")
        self.assertIn("stopped before step 1", self.say("accept workflow"))
        archive = self.put("Study.zip")
        self.assertIn("refused", self.say(request))
        self.assertFalse((self.root / "Study").exists())
        self.assertEqual(archive.read_text(), "original")

    def test_workflow_limit_never_truncates(self):
        for n in range(5):
            self.put(f"assignment_{n}.txt")
        self.assertIn("1–4", self.say("make a folder called Lab, copy my assignments there then zip it"))
        self.assertIsNone(self.ctx.workflow)
        self.assertEqual(len(list(self.root.iterdir())), 5)

    @skipUnless((Path(os.environ.get("VEYL_MINILM_DIR", "")) / "onnx/model_quantized.onnx").is_file(),
                "Optional quantized model unavailable")
    def test_real_contextual_model_suggestions(self):
        self.addCleanup(engine.cache_clear)
        self.ctx.remember(self.put("essay.txt"))
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"):
            for text, action in (("keep a spare of it in Work", "copy"), ("file this under Work", "move")):
                self.assertIn(f'{action} it to "Work"', self.say(text))
                self.say("cancel")
        self.assertFalse((self.root / "Work").exists())

    def test_selected_only_workflow(self):
        paths = [self.put("notes.txt"), self.put("extra.txt")]
        self.ctx._remember_search([str(paths[0])])
        preview = self.say("create a folder called Saved, copy selected files there and zip it")
        self.assertIn("notes.txt", preview)
        self.assertNotIn("extra.txt", preview)
        self.assertIn("3/3", self.say("accept workflow"))
        with ZipFile(self.root / "Saved.zip") as archive:
            self.assertEqual(archive.namelist(), ["notes.txt"])
        self.assertTrue(all(p.exists() for p in paths))

    def test_revoke_after_workflow_preview(self):
        path = self.put("Assignment.txt")
        self.say("Create a folder called Lab, move my assignments there and zip it")
        self.policy.rules[str(path)] = "blocked"
        self.assertIn("stopped before step 1", self.say("accept workflow"))
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_heading_collision(self):
        self.pdf()
        target = self.put("test - headed.pdf")
        self.assertIn("refused", self.say('add a heading "Coursework" to that pdf'))
        self.assertEqual(target.read_text(), "original")

    def test_fast_semantic_copy_move_rename_and_undo_real_files(self):
        self.addCleanup(engine.cache_clear)
        source = self.put("Lecture Notes.txt")
        (self.root / "College Work").mkdir()
        (self.root / "Class").mkdir()
        with patch.dict(os.environ, VEYL_SEMANTIC="fast"):
            self.assertIn('copy "Lecture Notes.txt" to "College Work"',
                          self.say('I would appreciate an extra copy of "Lecture Notes.txt" inside "College Work"'))
            self.assertEqual(list((self.root / "College Work").iterdir()), [])
            self.say("accept plan")
            copy = self.root / "College Work" / source.name
            self.assertEqual(copy.read_text(), "original")
            self.assertEqual(self.ctx.resolve(), copy)
            self.assertIn('move it to "Class"', self.say("can you stash it under Class"))
            self.assertTrue(copy.exists())
            self.say("accept plan")
            moved = self.root / "Class" / source.name
            self.assertEqual(self.ctx.resolve(), moved)
            self.assertFalse(copy.exists())
            self.say("undo the move")
            self.assertTrue(copy.exists())
            self.assertFalse(moved.exists())
            self.assertEqual(source.read_text(), "original")
            self.assertIn('rename it to "Term two"', self.say('could you retitle it as "Term two"'))
            self.say("accept plan")
            self.assertEqual(self.ctx.resolve().name, "Term two.txt")

    def test_fast_semantic_create_pdf_with_literal_type_and_name(self):
        self.addCleanup(engine.cache_clear)
        with patch.dict(os.environ, VEYL_SEMANTIC="fast"):
            self.assertIn('"Semester notes.pdf"', self.say('could you put together a blank PDF with the name "Semester notes"'))
            self.assertFalse((self.root / "Semester notes.pdf").exists())
            self.say("accept plan")
            with (self.root / "Semester notes.pdf").open("rb") as stream:
                self.assertEqual(len(PdfReader(stream).pages), 1)
            self.assertIn('"Lab Work"', self.say('get a fresh folder ready called "Lab Work"'))
            self.assertFalse((self.root / "Lab Work").exists())
            self.say("accept plan")
            self.assertTrue((self.root / "Lab Work").is_dir())

    def test_fast_semantic_refuses_mismatched_pdf_reference(self):
        self.addCleanup(engine.cache_clear)
        path = self.put("draft.txt")
        self.ctx.remember(path)
        with patch.dict(os.environ, VEYL_SEMANTIC="fast"):
            self.assertIn("not a PDF", self.say("Could you relocate that PDF under Class"))
            self.assertIsNone(self.ctx.language_dialogue)
            self.assertTrue(path.exists())

    def test_fast_semantic_stale_referent_and_correction(self):
        self.addCleanup(engine.cache_clear)
        path = self.put("draft.txt")
        self.ctx.remember(path)
        (self.root / "Work").mkdir()
        (self.root / "Class").mkdir()
        with patch.dict(os.environ, VEYL_SEMANTIC="fast"):
            self.assertIn('copy it to "Work"', self.say("I need another version of it in Work"))
            self.assertIn('"Class"', self.say("actually put it in Class"))
            path.write_text("changed")
            self.say("accept plan")
            self.assertFalse((self.root / "Class" / path.name).exists())
            self.assertFalse((self.root / "Work" / path.name).exists())
