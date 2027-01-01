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

    def test_copy_origin_after_rename_and_previous(self):
        source = self.put("essay.txt")
        self.ctx.remember(source)
        (self.root / "College").mkdir()
        self.say("put a copy of it in College")
        self.say("rename it to draft")
        copy = self.ctx.resolve()
        self.assertEqual(copy.name, "draft.txt")
        self.assertIn(str(source), self.say("use the original"))
        self.assertEqual(self.ctx.resolve(), source)
        self.say("use the previous file")
        self.assertEqual(self.ctx.resolve(), copy)

    def test_changed_original_cannot_be_recalled(self):
        source = self.put("essay.txt")
        self.ctx.remember(source)
        (self.root / "College").mkdir()
        self.say("put a copy of it in College")
        copy = self.ctx.resolve()
        source.write_text("different contents")
        self.assertIn("changed", self.say("use the original"))
        self.assertEqual(self.ctx.resolve(), copy)

    def test_pause_and_resume_creation(self):
        from veyl.window import chat_actions
        self.say("create a file called Homework")
        self.assertIn(("PDF", "PDF"), chat_actions(self.ctx))
        self.assertIn("Paused", self.say("hold on"))
        self.assertIn(("Resume", "resume"), chat_actions(self.ctx))
        self.say("help")
        self.assertIn("Homework", self.say("resume"))
        self.assertEqual(list(self.root.iterdir()), [])
        self.say("Word")
        self.assertTrue((self.root / "Homework.docx").exists())

    def test_read_only_aside_and_expiry(self):
        self.ctx.remember(self.put("essay.txt"))
        self.say("rename it")
        self.assertIn("essay.txt", self.say("where is it"))
        self.assertIn("essay.txt", self.say("recent files"))
        self.assertIn("Paused", self.say("pause"))
        with patch("veyl.session.monotonic", return_value=float("inf")):
            self.assertIn("expired", self.say("resume"))
        self.assertIsNone(self.ctx.language_dialogue)

    def test_change_workflow_step_then_execute(self):
        self.put("essay.txt")
        self.say("create a folder called School then copy essay.txt into it then rename it to lab")
        expiry = self.ctx.workflow.expires
        review = self.say("change step 3 to rename it to final")
        self.assertIn("final.txt", review)
        self.assertEqual(self.ctx.workflow.expires, expiry)
        self.assertFalse((self.root / "School").exists())
        self.assertIn("3/3", self.say("accept workflow"))
        self.assertTrue((self.root / "School" / "final.txt").exists())

    def test_stale_workflow_cannot_be_revised(self):
        source = self.put("essay.txt")
        self.say("create a folder called School then copy essay.txt into it")
        self.say("pause")
        source.write_text("new data")
        self.say("resume")
        self.assertIn("changed", self.say("change step 1 to create a folder called Work"))
        self.assertIsNone(self.ctx.workflow)
        self.assertFalse((self.root / "School").exists())

    def test_revision_rejects_extra_steps(self):
        self.put("essay.txt")
        self.say("create a folder called School then copy essay.txt into it")
        self.assertIn("refused", self.say("change step 2 to copy essay.txt into it then rename it to bad"))
        self.assertIsNone(self.ctx.workflow)
        self.assertFalse((self.root / "School").exists())

    def test_installed_benchmark_filters_remote_and_unrelated_tags(self):
        from veyl import benchmark
        tags = ["qwen2.5:3b", "qwen2.5:1.5b", "other:cloud", "other:7b"]
        with patch("veyl.ollama_planner.MODEL", tags[0]), patch(
                "veyl.ollama_planner._call_ollama", return_value={"models": [{"model": n} for n in tags]}):
            self.assertEqual(benchmark.installed_candidates(), tags[:2])

    def test_change_intent_preserves_folder_and_requires_review(self):
        source = self.put("notes.txt")
        self.ctx.remember(source)
        (self.root / "Class").mkdir()
        self.say("move it")
        self.say("Class")
        self.assertIn('copy it to "Class"', self.say("actually copy it instead"))
        self.assertFalse((self.root / "Class" / source.name).exists())
        self.say("accept plan")
        self.assertTrue(source.exists())
        self.assertTrue((self.root / "Class" / source.name).exists())
        self.assertEqual(self.ctx.transfer_preference, "copy")
        self.assertIn("last corrected", self.say("set up a folder called NewClass with notes.txt"))
        self.assertFalse((self.root / "NewClass").exists())
        self.say("clear context")
        self.assertIsNone(self.ctx.transfer_preference)

    def test_desktop_chat_widgets(self):
        import tkinter as tk
        from veyl.window import VeylWindow
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(root.destroy)
        root.withdraw()
        app = VeylWindow(root)
        app.context = self.ctx
        self.say("create a file called Class")
        app.refresh_actions()
        labels = [b.cget("text") for b in app.actions.winfo_children()]
        self.assertIn("Word", labels)
        app.entry.insert(0, "draft in progress")
        app.quick_reply("PDF")
        self.assertEqual(app.entry.get(), "draft in progress")
        self.assertFalse(app.job.busy)
        app.append_result("You: test\n")
        self.assertTrue(app.results.tag_ranges("you"))
        self.assertTrue(app.results.tag_ranges("assistant"))
        app.entry.delete(0, "end")
        self.say("cancel")
        review = self.say("set up a folder called Study with blank draft.txt")
        app.append_result(review + "\n")
        app.refresh_actions()
        self.assertTrue(app.results.tag_ranges("step"))
        with patch("veyl.window.simpledialog.askinteger", return_value=2):
            app.revise_step()
        self.assertIn("change step 2 to", app.entry.get())
        self.assertFalse((self.root / "Study").exists())

    def test_goal_assembles_real_documents_and_checks_dependencies(self):
        from openpyxl import load_workbook
        review = self.say("set up a folder called Semester with blank notes.txt and blank marks.xlsx")
        self.assertIn("3. Create", review)
        folder = self.root / "Semester"
        self.assertFalse(folder.exists())
        self.assertIn("3/3", self.say("accept workflow"))
        self.assertTrue((folder / "notes.txt").is_file())
        book = load_workbook(folder / "marks.xlsx")
        self.assertTrue(book.sheetnames)
        book.close()

    def test_goal_clarifies_each_file_and_preserves_original(self):
        source = self.put("essay.txt")
        self.assertIn("destination folder", self.say("set up a folder with essay.txt and draft.docx"))
        self.assertIn("essay.txt", self.say("Course"))
        self.assertIn("draft.docx", self.say("copy"))
        self.assertIn("Review", self.say("blank"))
        self.assertFalse((self.root / "Course").exists())
        self.assertIn("3/3", self.say("accept workflow"))
        self.assertEqual(source.read_bytes(), (self.root / "Course" / source.name).read_bytes())

    def test_goal_existing_folder_and_stale_source(self):
        folder = self.root / "Study"
        folder.mkdir()
        self.put("a.txt")
        source = self.put("b.txt")
        review = self.say("move a.txt and b.txt into folder Study")
        self.assertIn("2. Move", review)
        self.assertNotIn("Create folder", review)
        source.write_text("changed after preview")
        self.assertIn("stopped before step 1", self.say("accept workflow"))
        self.assertFalse(list(folder.iterdir()))

    def test_goal_refuses_collisions_bulk_and_unsafe_requests(self):
        self.put("a.txt")
        for phrase in ("copy a.txt and a.txt into a new folder called Backup",
                       "prepare a folder called Lab with blank ../x.txt",
                       "plan delete a.txt in folder Lab",
                       "create a folder named Lab with " + ", ".join(f"blank f{i}.txt" for i in range(6))):
            self.say(phrase)
            self.assertIsNone(self.ctx.workflow)
        self.assertFalse((self.root / "Lab").exists())

    def test_goal_model_cannot_supply_commands_or_rename_inputs(self):
        import json
        self.put("a.txt")
        request = "plan a spare of a.txt inside the Projects folder"
        for name, action, folder in [("secret.txt", "copy", "Projects"), ("a.txt", "move", "Projects"),
                                     ("a.txt", "copy", "Invented"), ("a.txt", "delete", "Projects")]:
            self.planner.describe_goal.return_value = json.dumps(
                {"folder": folder, "items": [{"name": name, "action": action}]})
            self.assertIn("couldn't verify", self.say(request))
            self.assertIsNone(self.ctx.workflow)
        self.planner.describe_goal.return_value = json.dumps(
            {"folder": "Projects", "items": [{"name": "a.txt", "action": "copy"}]})
        self.assertIn("2. Copy", self.say(request))
        self.assertFalse((self.root / "Projects").exists())
        self.say("cancel")

    def test_order_dependencies_and_pdf_steps(self):
        review = self.say("copy essay.txt into it after create a folder called School")
        self.assertIn("File not found", review)
        self.put("essay.txt")
        review = self.say("copy essay.txt into it after create a folder called School")
        self.assertIn("1. Create folder", review)
        self.assertIn("2. Copy", review)
        self.say("cancel")
        review = self.say("create a PDF called form with 3 blank pages, rotate page 2 of it by 90 degrees save as turned.pdf, count pages in it")
        self.assertIn("Review", review)
        self.assertIn("3/3", self.say("accept workflow"))
        self.assertTrue((self.root / "turned.pdf").exists())

    def test_model_decomposition_checks_complete_request(self):
        import json
        self.put("essay.txt")
        (self.root / "School").mkdir()
        rows = [{"phrase": "copy essay.txt into School", "intent": "copy", "evidence": "copy",
                 "slots": {"source": "essay.txt", "folder": "School"}},
                {"phrase": "give it a new name final", "intent": "rename", "evidence": "name",
                 "slots": {"source": "it", "name": "final"}}]
        self.planner.describe_goal.return_value = json.dumps({"steps": rows})
        request = "plan copy essay.txt into School and give it a new name final"
        self.assertIn("Review", self.say(request.removeprefix("plan ")))
        self.assertFalse((self.root / "School" / "essay.txt").exists())
        self.say("cancel")
        self.assertIn("couldn't verify", self.say(request + " for someone else"))
        self.assertIsNone(self.ctx.workflow)
        rows[1]["slots"]["name"] = "invented"
        self.planner.describe_goal.return_value = json.dumps({"steps": rows})
        self.assertIn("couldn't verify", self.say(request))
        self.assertIsNone(self.ctx.workflow)

    def test_actual_count_drives_last_page_and_avoids_repeat_read(self):
        review = self.say("create a PDF called Form with 3 blank pages then count pages in it then rotate the last page of it by 90 degrees save as done.pdf")
        self.assertIn("the last page", review)
        with patch("veyl.pdf_tools.pdf_page_count", side_effect=AssertionError("repeated inspection")):
            self.assertIn("3/3", self.say("accept workflow"))
        with (self.root / "done.pdf").open("rb") as f:
            self.assertEqual([p.rotation for p in PdfReader(f).pages], [0, 0, 90])

    def test_correct_page_and_rollback_single_step_continuation(self):
        self.say("create a PDF called Form with 2 blank pages then rotate page 5 of it by 90 degrees save as done.pdf")
        reply = self.say("accept workflow")
        self.assertIn("has 2 page", reply)
        self.assertNotIn("might have changed", reply)
        source = self.root / "Form.pdf"
        stamp = source.stat().st_mtime_ns
        self.assertIn("doesn't work", self.say("9"))
        self.assertIn("Only the remaining", self.say("last"))
        self.assertFalse((self.root / "done.pdf").exists())
        self.assertIn("1/1", self.say("accept workflow"))
        self.assertEqual(stamp, source.stat().st_mtime_ns)
        self.assertIn("confirm rollback", self.say("rollback last workflow"))
        self.assertIn("1 change", self.say("confirm rollback"))
        self.assertTrue(source.exists())
        self.assertFalse((self.root / "done.pdf").exists())

    def test_correct_range_and_block_stale_checkpoint(self):
        self.say("create a PDF called Form with 2 blank pages then extract pages 1 to 5 from it save as subset.pdf")
        self.assertIn("page range", self.say("accept workflow"))
        self.assertIn("doesn't work", self.say("2-1"))
        (self.root / "Form.pdf").write_bytes(b"changed")
        self.assertIn("changed", self.say("1-2"))
        self.assertIsNone(self.ctx.workflow)

    def test_collision_redirects_downstream_checks_without_overwriting(self):
        self.say("create a file called draft.txt then rename it to final")
        taken = self.put("draft.txt")
        self.assertIn("other filename", self.say("accept workflow"))
        self.assertIn("doesn't work", self.say("../escape.txt"))
        self.assertIn("doesn't work", self.say("wrong.pdf"))
        self.assertIn("alternate.txt", self.say("alternate.txt"))
        self.assertIn("2/2", self.say("accept workflow"))
        self.assertTrue((self.root / "final.txt").exists())
        self.assertEqual(taken.read_text(), "original")

    def test_recover_read_failure_without_replaying_mutation(self):
        original = self.ctx.executor
        def transient(name, args):
            if name == "pdf_page_count":
                return {"error": "Read temporarily unavailable"}
            return original(name, args)
        self.ctx.executor = transient
        self.say("create a PDF called Form then count pages in it")
        self.assertIn("Retry the interrupted read", self.say("accept workflow"))
        self.ctx.executor = original
        self.assertIn("Only the remaining", self.say("retry"))
        self.assertIn("1/1", self.say("accept workflow"))

    def test_explicit_twelve_step_workflow_recovery(self):
        self.assertIn("12. Create", self.say(" then ".join(f"create a file called note{i}.txt" for i in range(12))))
        self.assertIn("12/12", self.say("accept workflow"))
        self.assertIn("confirm rollback", self.say("rollback last workflow"))
        self.assertIn("12 change", self.say("confirm rollback"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_choose_ambiguous_workflow_input_then_review(self):
        self.put("essay.txt")
        self.put("essay.pdf")
        question = self.say("create a folder called School then copy essay into it")
        self.assertIn("Choose a number", question)
        self.assertIn("Choose a number", self.say("8"))
        self.assertIn("Review", self.say("2"))
        self.assertFalse((self.root / "School").exists())
        self.assertIn("2/2", self.say("accept workflow"))
        self.assertTrue((self.root / "School" / "essay.txt").exists())

    def test_no_rebinding_changed_choice(self):
        self.put("essay.txt")
        pdf = self.put("essay.pdf")
        self.say("create a folder called School then copy essay into it")
        pdf.write_text("replaced")
        self.assertIn("changed", self.say("1"))
        self.assertIsNone(self.ctx.workflow)

    def test_cancel_and_expire_repair(self):
        for reply in ("cancel", "last"):
            self.pdf()
            self.say("count pages in test.pdf then rotate page 4 of it by 90 degrees save as result.pdf")
            self.assertIn("has 2 page", self.say("accept workflow"))
            if reply == "cancel":
                self.assertIn("cancelled", self.say(reply))
            else:
                with patch("veyl.followups.monotonic", return_value=float("inf")):
                    self.assertIn("expired", self.say(reply))
            self.assertIsNone(self.ctx.workflow)
            self.assertFalse((self.root / "result.pdf").exists())

    def test_midflight_conflict_repairs_only_unfinished_outputs(self):
        original = self.ctx.executor
        calls = []
        def concurrent_file(name, args):
            calls.append(name)
            result = original(name, args)
            if name == "create_folder":
                self.put("draft.txt")
            return result
        self.ctx.executor = concurrent_file
        self.say("create a folder called Coursework then create a file called draft.txt then move it to Coursework")
        self.assertIn("other filename", self.say("accept workflow"))
        self.assertEqual(calls, ["create_folder"])
        self.assertIn("Only the remaining", self.say("revised.txt"))
        self.assertIn("2/2", self.say("accept workflow"))
        self.assertEqual(calls, ["create_folder", "create_file", "move_file"])
        self.assertEqual((self.root / "draft.txt").read_text(), "original")
        self.assertTrue((self.root / "Coursework" / "revised.txt").exists())

    def test_presence_plans_only_missing_results_and_verifies_again(self):
        source = self.put("essay.txt")
        folder = self.root / "School"
        folder.mkdir()
        existing = folder / "marks.txt"
        existing.write_text("keep")
        phrase = "make sure the School folder has essay.txt and marks.txt"
        review = self.say(phrase)
        self.assertIn("already present", review)
        self.assertEqual([step.action for step in self.ctx.workflow.steps], ["copy_file"])
        self.assertFalse((folder / "essay.txt").exists())
        self.assertIn("Goal verified", self.say("accept workflow"))
        self.assertEqual(source.read_bytes(), (folder / source.name).read_bytes())
        self.assertEqual(existing.read_text(), "keep")
        self.assertIn("No changes needed", self.say(phrase))
        self.assertIsNone(self.ctx.workflow)
        existing.unlink()
        self.assertIn("expected file", self.say("goal status"))
        self.say("clear context")
        self.assertIn("No workflow", self.say("goal status"))
        self.planner.describe_goal.assert_not_called()

    def test_presence_explicit_blank_and_copy(self):
        self.put("essay.txt")
        self.assertIn("no exact match", self.say("ensure Study contains essay.txt and missing.txt"))
        self.assertFalse((self.root / "Study").exists())
        self.assertIn("Review", self.say("blank"))
        self.assertIn("3/3", self.say("accept workflow"))
        self.assertEqual((self.root / "Study" / "missing.txt").read_bytes(), b"")
        self.assertIn("Goal verified", self.say("did it work?"))

    def test_presence_selection_and_stale_choices(self):
        self.put("essay.txt")
        source = self.root / "Other"
        source.mkdir()
        (source / "essay.txt").write_text("selected")
        reply = self.say("ensure School contains essay.txt")
        self.assertIn("Which source", reply)
        number = next(line.split(".")[0] for line in reply.splitlines() if "Other" in line)
        (source / "essay.txt").write_text("changed source")
        self.assertIn("changed", self.say(number))
        self.assertIsNone(self.ctx.workflow)

    def test_retained_file_change_blocks_before_writing(self):
        folder = self.root / "Study"
        folder.mkdir()
        retained = folder / "existing.txt"
        retained.write_text("keep")
        self.put("other.txt")
        self.say("ensure Study contains existing.txt and other.txt")
        retained.unlink()
        self.assertIn("stopped before step 1", self.say("accept workflow"))
        self.assertFalse((folder / "other.txt").exists())
        self.assertIn("incomplete", self.say("goal status"))

    def test_final_audit_detects_lost_earlier_output(self):
        original = self.ctx.executor
        first = self.root / "one.txt"
        def race(name, args):
            result = original(name, args)
            if args.get("path") == str(self.root / "two.txt"):
                first.unlink()
            return result
        self.ctx.executor = race
        self.say("create a file called one.txt then create a file called two.txt")
        report = self.say("accept workflow")
        self.assertIn("could not be verified", report)
        self.assertNotIn("Workflow completed", report)
        self.assertIn("expected file, found missing", self.say("check goal"))

    def test_goal_status_redacts_revoked_paths(self):
        self.say("create a file called one.txt then rename it to secret")
        self.assertIn("Goal verified", self.say("accept workflow"))
        self.policy.rules[str(self.root / "secret.txt")] = "blocked"
        report = self.say("goal status")
        self.assertIn("no longer accessible", report)
        self.assertNotIn("secret", report)

    def test_long_model_plan_uses_validated_steps_and_single_model_call(self):
        import json
        rows = [{"phrase": f"create a file called f{i}.txt", "intent": "create_file",
                 "evidence": "create", "slots": {"name": f"f{i}.txt"}} for i in range(8)]
        self.planner.describe_goal.return_value = json.dumps({"steps": rows})
        request = "plan " + " also ".join(row["phrase"] for row in rows)
        self.assertIn("8. Create", self.say(request))
        self.planner.describe_goal.assert_called_once()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn("Goal verified", self.say("accept workflow"))

    def test_replan_only_missing_result_never_overwrites(self):
        self.put("notes.txt")
        self.put("essay.txt")
        self.say("ensure Class contains notes.txt and essay.txt")
        self.assertIn("Goal verified", self.say("accept workflow"))
        copy = self.root / "Class" / "notes.txt"
        copy.unlink()
        self.assertIn("Review", self.say("replan goal"))
        self.assertEqual(len(self.ctx.workflow.steps), 1)
        self.assertFalse(copy.exists())
        self.assertIn("Goal verified", self.say("accept workflow"))
        copy.write_text("manually edited")
        self.assertIn("changed", self.say("replan goal"))
        self.assertIsNone(self.ctx.workflow)
        self.assertEqual(copy.read_text(), "manually edited")

    def test_model_layout_selects_tools_from_current_workspace(self):
        import json
        self.planner.describe_goal.return_value = json.dumps({
            "folder": "Class", "items": [{"name": "notes.txt", "action": "ensure"}]})
        self.put("notes.txt")
        phrase = "I need notes.txt available inside the Class folder"
        self.assertIn("Review", self.say(phrase))
        self.assertEqual([s.action for s in self.ctx.workflow.steps], ["create_folder", "copy_file"])
        self.assertIn("Goal verified", self.say("accept workflow"))
        self.assertIn("No changes needed", self.say(phrase))
        self.assertEqual(self.planner.describe_goal.call_count, 2)

    def test_task_across_sessions_replans_without_replaying(self):
        from veyl.memory import MemoryStore
        db = self.root.parent / "tasks.db"
        self.ctx.memory = MemoryStore(db)
        self.assertIn("off", self.say("remember task school"))
        self.assertFalse(db.exists())
        self.say("memory on")
        self.put("essay.txt")
        self.say("ensure School contains essay.txt")
        self.assertIn("Goal verified", self.say("accept workflow"))
        self.assertIn("Saved task", self.say("remember task school"))
        self.ctx = SessionContext(memory=MemoryStore(db))
        self.assertIn("school", self.say("list tasks"))
        self.assertIn("No changes needed", self.say("recall task School"))
        path = self.root / "School" / "essay.txt"
        path.unlink()
        self.assertIn("Review", self.say("recall task school"))
        self.assertFalse(path.exists())
        self.say("cancel")
        self.assertIn("forgotten", self.say("forget task school"))
        self.assertIn("No matching", self.say("recall task school"))

    def test_clear_memory_removes_task(self):
        from veyl.memory import MemoryStore
        self.ctx.memory = MemoryStore(self.root.parent / "tasks.db")
        self.say("memory on")
        self.put("essay.txt")
        self.say("ensure School contains essay.txt")
        self.say("accept workflow")
        self.assertIn("Saved task", self.say("remember task class"))
        self.say("memory off")
        self.say("memory on")
        self.assertIn("none", self.say("list tasks"))

    def test_cancelled_switch_does_not_teach(self):
        self.ctx.remember(self.put("notes.txt"))
        self.say("move it")
        self.say("Class")
        self.say("actually copy it instead")
        self.say("cancel")
        self.assertIsNone(self.ctx.transfer_preference)

    def test_app_sequence_review_and_cancellation(self):
        from veyl.apps import AppController
        controller = AppController()
        with patch("veyl.apps._executable", return_value=self.root / "fake.exe"), patch("veyl.apps._launch") as launch:
            def offer():
                return route_request("open Notepad and Calculator", context=self.ctx,
                                     planner=self.planner, apps=controller, window_session=Mock(),
                                     read_command=Mock(), request_user=lambda _: "y")
            self.assertIn("accept apps", offer())
            self.say("cancel")
            launch.assert_not_called()
            self.assertIn("accept apps", offer())
            self.assertIn("Launch requested", self.say("accept apps"))
            self.assertEqual(launch.call_count, 2)
            self.planner.describe_goal.assert_not_called()

    def test_model_routing_and_reasoning_score(self):
        from veyl.ollama_planner import OllamaPlanner
        from veyl.benchmark import reasoning_benchmark
        with patch.dict(os.environ, VEYL_FAST_MODEL="tiny", VEYL_REASONING_MODEL="large"), patch(
                "veyl.ollama_planner._chat", return_value={"message": {"content": "{}"}}) as chat:
            planner = OllamaPlanner()
            planner.classify("report needs a new name final")
            self.assertEqual(chat.call_args.kwargs["model"], "tiny")
            planner.classify("actually use that one")
            self.assertEqual(chat.call_args.kwargs["model"], "large")
            planner.describe_goal("short", "prompt")
            self.assertEqual(chat.call_args.kwargs["model"], "large")
            chat.reset_mock()
            score = reasoning_benchmark("pinned")
            self.assertEqual(score["correct"], 1)
            self.assertEqual(chat.call_count, score["total"])
            self.assertTrue(all(c.kwargs["model"] == "pinned" for c in chat.call_args_list))

    def test_app_change_blocks_entire_batch_and_unknown_target(self):
        from veyl.app_commands import offer_apps
        controller = Mock()
        controller.resolve_launch.side_effect = ["a", "b", "a", "changed"]
        self.assertIn("accept apps", offer_apps("open Notepad and Paint", self.ctx, controller, self.planner, None))
        self.assertIn("changed", self.say("accept apps"))
        self.assertIn("Nothing launched", offer_apps("open Notepad and Paint and Unknown",
                                                    self.ctx, controller, self.planner, None))
        controller.open.assert_not_called()
        self.planner.describe_goal.assert_not_called()

    def test_indirect_launch_requires_matching_names_and_order(self):
        from veyl.app_commands import app_sequence
        names = ("notepad", "calculator")
        request = "I need Calculator and Notepad ready for class"
        self.planner.describe_goal.return_value = '{"open":["Notepad","Calculator"]}'
        with self.assertRaises(ValueError):
            app_sequence(request, names, self.planner)
        self.planner.describe_goal.return_value = '{"open":["Calculator","Notepad"]}'
        self.assertEqual(app_sequence(request, names, self.planner), ["calculator", "notepad"])

    def test_reasoning_fixture_checks_arguments_and_order(self):
        from veyl.benchmark import reasoning_benchmark
        replies = [
            '{"folder":"School","items":[{"name":"essay.txt","action":"ensure"},{"name":"notes.txt","action":"ensure"}]}',
            '{"folder":"Archive","items":[{"name":"essay.txt","action":"copy"}]}',
            '{"folder":"Class","items":[{"name":"notes.txt","action":"create"}]}',
            '{"folder":"","items":[{"name":"essay.txt","action":"copy"}]}',
            '{"steps":[{"phrase":"copy essay.txt into School","intent":"copy","evidence":"copy",'
            '"slots":{"source":"essay.txt","folder":"School"}},{"phrase":"give it a new name final",'
            '"intent":"rename","evidence":"name","slots":{"source":"it","name":"final"}}]}',
            '{"open":["Calculator","Notepad"]}', '{}']
        with patch("veyl.ollama_planner.OllamaPlanner.describe_goal", side_effect=replies):
            self.assertEqual(reasoning_benchmark("test")["correct"], 7)
