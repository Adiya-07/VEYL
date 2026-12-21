"""Semantic interpretation, exact evidence, dialogue and real routing."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.path_policy import AccessPolicy
from veyl.session import SessionContext
from veyl.understanding import decode, fallback_allowed, propose, OPERATIONS
from veyl.router import route_request


def response(intent, evidence, **slots):
    return json.dumps({"intent": intent, "evidence": evidence, "slots": slots})


class UnderstandingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.pdf = self.root / "report.pdf"
        self.pdf.write_text("report")
        self.backup = self.root / "backup"
        self.backup.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        policy = patch.object(AccessPolicy, "load", return_value=self.policy)
        policy.start()
        self.addCleanup(policy.stop)
        for module in ("language", "semantic", "image_commands", "media_commands",
                       "archive_commands", "conversion_commands", "pdf_commands"):
            workspace = patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root)
            workspace.start()
            self.addCleanup(workspace.stop)
        self.execute = Mock(return_value={"result": "ok"})
        self.context = SessionContext(self.execute)
        self.planner = Mock()
        self.apps = Mock()
        self.confirm = Mock(return_value="n")
        self.window = Mock()

    def route(self, text):
        result = self.context.handle(text)
        if result is not None:
            return result
        return route_request(text, planner=self.planner, context=self.context,
                             apps=self.apps, window_session=self.window, read_command=Mock(),
                             request_user=self.confirm)

    def test_paraphrase_beyond_old_grammar_requires_review(self):
        # This phrasing is not part of VEYL's deterministic grammar.
        text = "report needs the new name final"
        self.planner.understand.return_value = response("rename", "new name", source="report", name="final")
        self.assertIn('rename "report" to "final"', self.route(text))
        self.execute.assert_not_called()
        self.assertIn("accept plan", self.route("yes"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("accept plan"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.pdf), "new_name": "final.pdf"})
        self.planner.understand.assert_called_once_with(text)

    def test_missing_destination_then_natural_answer(self):
        text = "report needs to be relocated"
        self.planner.understand.return_value = response("move", "relocated", source="report")
        self.assertIn("Which destination", self.route(text))
        self.assertIn('move "report" to "backup"', self.route("to backup please"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("accept plan"), "ok")
        self.execute.assert_called_once_with("move_file", {"source": str(self.pdf), "destination_folder": str(self.backup)})

    def test_missing_slots_are_requested_in_order(self):
        self.planner.understand.return_value = response("rename", "new name")
        self.assertIn("Which file", self.route("I need a new name"))
        self.assertIn("What exact name", self.route("report"))
        self.assertIn('rename "report" to "final"', self.route("call it final"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("accept plan"), "ok")

    def test_semantic_then_collision_dialogue_then_confirmation(self):
        txt = self.root / "report.txt"
        txt.write_text("other")
        self.planner.understand.return_value = response("rename", "new name", source="report", name="final")
        self.route("report needs the new name final")
        self.assertIn("Which file", self.route("accept plan"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("the PDF one"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.pdf), "new_name": "final.pdf"})
        self.planner.understand.assert_called_once()

    def test_reference_resolves_verified_context(self):
        self.context.remember(self.pdf)
        self.planner.understand.return_value = response("copy", "spare copy", source="that document", folder="backup")
        self.assertIn('copy it to "backup"', self.route("a spare copy of that document belongs in backup"))
        self.assertEqual(self.route("accept plan"), "ok")
        self.execute.assert_called_once_with("copy_file", {"source": str(self.pdf), "destination_folder": str(self.backup)})

    def test_reference_changed_after_proposal(self):
        self.context.remember(self.pdf)
        self.planner.understand.return_value = response("rename", "new name", source="that document", name="final")
        self.route("that document needs the new name final")
        self.pdf.write_text("changed")
        self.assertIn("changed", self.route("accept plan"))
        self.execute.assert_not_called()

    def test_declining_existing_confirmation_still_prevents_action(self):
        from veyl.executor import execute_tool_call
        self.context = SessionContext(lambda name, args: execute_tool_call(name, args, request_user=self.confirm))
        self.planner.understand.return_value = response("rename", "new name", source="report", name="final")
        with patch("veyl.executor._log"):
            self.route("report needs the new name final")
            result = self.route("accept plan")
        self.assertIn("declined", result.lower())
        self.confirm.assert_called_once()
        self.assertTrue(self.pdf.is_file())
        self.assertFalse((self.root / "final.pdf").exists())

    def test_cancel_expire_and_new_commands(self):
        self.planner.understand.return_value = response("rename", "new name", source="report", name="final")
        self.route("report needs the new name final")
        self.assertIn("cancelled", self.route("cancel"))
        self.assertIsNone(self.context.language_dialogue)
        self.route("report needs the new name final")
        with patch("veyl.understanding.monotonic", return_value=10**12):
            self.assertIn("expired", self.route("accept plan"))
        self.execute.assert_not_called()
        self.route("report needs the new name final")
        self.route("copy report to backup")
        self.assertIsNone(self.context.language_dialogue)
        self.execute.assert_called_once_with("copy_file", {"source": str(self.pdf), "destination_folder": str(self.backup)})

    def test_missing_slot_is_not_filled_by_new_command(self):
        self.planner.understand.return_value = response("rename", "new name", source="report")
        self.route("report needs a new name")
        self.route("copy report to backup")
        self.execute.assert_called_once_with("copy_file", {"source": str(self.pdf), "destination_folder": str(self.backup)})
        self.assertIsNone(self.context.language_dialogue)

    def test_model_unavailable_does_not_break_local_commands(self):
        self.planner.understand.side_effect = RuntimeError("unavailable")
        self.assertIn("couldn't safely interpret", self.route("report needs a new name"))
        self.assertEqual(self.route("rename report to final"), "ok")
        self.execute.assert_called_once()
        self.planner.understand.assert_called_once()

    def test_local_commands_do_not_call_model(self):
        self.assertEqual(self.route("rename report to final"), "ok")
        self.planner.understand.assert_not_called()

    def test_execution_failure_never_reinterprets(self):
        self.execute.return_value = {"error": "User declined"}
        self.assertIn("declined", self.route("rename report to final"))
        self.planner.understand.assert_not_called()

    def test_pdf_page_operation_uses_existing_executor(self):
        self.planner.understand.return_value = response("pdf_rotate", "turned", source="report",
                                                       page="second", angle="quarter turn", direction="left")
        result = self.route("I want the second page of report turned a quarter turn to the left")
        self.assertIn('rotate page 2 of "report" by 270 degrees', result)
        self.execute.assert_not_called()
        self.route("accept plan")
        self.execute.assert_called_once_with("pdf_rotate", {
            "source": str(self.pdf), "destination": str(self.root / "report_rotated.pdf"), "page": 2, "angle": 270})

    def test_app_semantic_and_review(self):
        self.planner.understand.return_value = response("open_app", "fire up", app="notepad")
        self.apps.open.return_value = "Launch requested"
        self.assertIn("open notepad", self.route("could you fire up notepad for me?"))
        self.apps.open.assert_not_called()
        self.assertEqual(self.route("accept plan"), "Launch requested")
        self.apps.open.assert_called_once_with("notepad", request_user=self.confirm)

    def test_window_semantic_and_review(self):
        self.planner.understand.return_value = response("focus_window", "foreground", window="Editor")
        with patch("veyl.app_commands.control_window", return_value="Focus requested") as control:
            self.assertIn("focus window Editor", self.route("I'd like Editor in the foreground"))
            control.assert_not_called()
            self.assertEqual(self.route("accept plan"), "Focus requested")
            control.assert_called_once()

    def test_conversion_missing_format(self):
        self.planner.understand.return_value = response("convert", "convert", source="report")
        self.assertIn("Which file format", self.route("convert report"))
        self.assertIn('convert "report" to png', self.route("as PNG format"))
        self.execute.assert_not_called()
        with patch("veyl.conversion_commands.convert_file", return_value=None) as convert:
            self.assertIn("cancelled", self.route("accept plan"))
            convert.assert_called_once()

    def test_exact_evidence_rejects_invented_paths_and_partial_names(self):
        text = 'please give "annual report.pdf" a new name final'
        for slots in ({"source": "report.pdf", "name": "final"},
                      {"source": "report", "name": "final"},
                      {"source": "annual report.pdf", "name": "/invented"},
                      {"source": "annual report.pdf", "name": "annual report.pdf"}):
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                decode(response("rename", "new name", **slots), text)
        valid = decode(response("rename", "new name", source="annual report.pdf", name="final"), text)
        self.assertEqual(valid.command(), 'rename "annual report.pdf" to "final"')

    def test_explicit_wrong_action_rejected(self):
        with self.assertRaises(ValueError):
            decode(response("move", "inside", source="report", folder="backup"),
                   "could you copy report inside backup?")
        with self.assertRaises(ValueError):
            decode(response("delete", "remove", source="report"), "remove the second page from report")

    def test_reject_missing_numeric_constraints(self):
        with self.assertRaises(ValueError):
            decode(response("resize_image", "width", source="photo", width="800"),
                   "the width of photo should be 800 but height should be 600")
        with self.assertRaises(ValueError):
            decode(response("pdf_rotate", "rotate", source="report", page="2", angle="90"),
                   "rotate page 2 of report 90 degrees counterclockwise")

    def test_model_response_shape_and_tool_injection_rejected(self):
        text = "report needs a new name final"
        invalid = [
            '{"intent":"rename","intent":"delete","evidence":"name","slots":{}}',
            '{"intent":"shell","evidence":"name","slots":{}}',
            '{"intent":"rename","evidence":"name","slots":{"source":"report","name":"final","command":"rm"}}',
            '{"intent":"rename","evidence":"name","slots":{"source":true}}',
            '{"intent":"rename","evidence":"invented","slots":{}}',
            '{"intent":"rename","evidence":"name","slots":{},"execute":true}',
        ]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode(raw, text)

    def test_unsafe_inputs_never_call_model_or_executor(self):
        for text in ("if necessary open notepad", "open notepad if the file exists",
                     "how do I delete report?", "delete report and open notepad",
                     "don't rename report", "delete report?", "rename report; delete backup"):
            with self.subTest(text=text):
                self.route(text)
        self.planner.understand.assert_not_called()
        self.execute.assert_not_called()
        self.apps.open.assert_not_called()

    def test_quoted_reference_is_not_a_pronoun(self):
        with self.assertRaises(ValueError):
            decode(response("rename", "new name", source="it", name="final"),
                   'give "it" the new name final')

    def test_read_search_requires_review_and_preserves_format(self):
        text = "find every PDF in backup"
        plan = decode(response("find_format", "find", format="PDF", folder="backup"), text)
        self.assertEqual(plan.command(), 'find all .pdf files in "backup"')

    def test_image_paraphrase_reaches_real_resize_backend(self):
        from PIL import Image
        photo = self.root / "holiday.png"
        Image.new("RGB", (96, 64), "blue").save(photo)
        self.confirm.return_value = "y"
        self.planner.understand.return_value = response("resize_image", "width", source="holiday", width="48")
        self.assertIn('resize "holiday" to 48 pixels wide', self.route("The width of holiday should be 48 pixels"))
        self.assertFalse((self.root / "holiday_resize.png").exists())
        self.assertIn("Saved:", self.route("accept plan"))
        with Image.open(self.root / "holiday_resize.png") as result:
            self.assertEqual(result.size, (48, 32))
        with Image.open(photo) as original:
            self.assertEqual(original.size, (96, 64))
        self.confirm.assert_called_once()

    def test_archive_paraphrase_reaches_real_zip_backend(self):
        from zipfile import ZipFile
        (self.backup / "notes.txt").write_text("notes")
        self.confirm.return_value = "y"
        self.planner.understand.return_value = response("zip", "bundle", source="backup", output="archive.zip")
        self.assertIn('zip "backup" as "archive.zip"', self.route("I need a bundle of backup named archive.zip"))
        self.assertIn("Saved:", self.route("accept plan"))
        with ZipFile(self.root / "archive.zip") as archive:
            self.assertTrue(any(name.endswith("notes.txt") for name in archive.namelist()))
        self.assertTrue((self.backup / "notes.txt").exists())

    def test_pdf_count_semantic_reaches_real_pdf_backend(self):
        from pypdf import PdfWriter
        from veyl.executor import execute_tool_call
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=100, height=100)
        writer.write(self.pdf)
        self.context = SessionContext(lambda name, args: execute_tool_call(name, args, request_user=self.confirm))
        self.planner.understand.return_value = response("pdf_count", "page count", source="report")
        with patch("veyl.executor._log"):
            self.assertIn('how many pages are in "report"', self.route("Could you tell me the page count for report?"))
            self.assertEqual(self.route("accept plan"), "3 page(s).")
        self.confirm.assert_not_called()

    def test_gui_and_cli_share_semantic_dialogue(self):
        from veyl.window import VeylWindow
        from veyl import main
        gui = VeylWindow.__new__(VeylWindow)
        gui.context, gui.apps, gui.window_session = self.context, self.apps, self.window
        gui.planner, gui.confirm = self.planner, self.confirm
        self.planner.understand.return_value = response("rename", "new name", source="report")
        self.assertIn("What exact name", gui.run("report needs a new name"))
        self.assertIn("accept plan", gui.run("call it final"))
        self.assertEqual(gui.run("accept plan"), "ok")
        self.execute.assert_called_once()
        self.execute.reset_mock()
        self.planner.understand.reset_mock()
        with patch.object(main, "SessionContext", return_value=self.context), \
             patch.object(main, "OllamaPlanner", return_value=self.planner), \
             patch.object(main, "AppController", return_value=self.apps), \
             patch.object(main, "WindowSession", return_value=self.window), \
             patch.object(main, "cleanup_expired"), \
             patch.object(main, "handle_permission", return_value=False), \
             patch.object(main, "handle_recovery", return_value=False), \
             patch.object(main, "handle_undo", return_value=False), \
             patch("builtins.input", side_effect=["report needs a new name", "call it final", "accept plan", "quit"]), \
             patch("builtins.print"):
            main.main()
        self.execute.assert_called_once_with("rename_file", {"source": str(self.pdf), "new_name": "final.pdf"})
        self.planner.understand.assert_called_once()

    def test_explicit_second_filename_cannot_be_dropped(self):
        with self.assertRaises(ValueError):
            decode(response("move", "relocate", source="report.pdf", folder="backup"),
                   "relocate report.pdf other.txt to backup")

    def test_supported_repeated_literal_arguments(self):
        plan = decode(response("pdf_extract", "extract", source="report", start_page="2", end_page="2"),
                      "extract the range from page 2 to page 2 in report")
        self.assertEqual(plan.command(), 'extract pages 2 to 2 from "report"')

    def test_typo_in_action_is_only_a_reviewed_proposal(self):
        self.planner.understand.return_value = response("rename", "renmae", source="report", name="final")
        self.assertIn("accept plan", self.route("renmae report to final"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("accept plan"), "ok")
        self.execute.assert_called_once()

    def test_typo_in_filename_is_not_repaired_by_model(self):
        with self.assertRaises(ValueError):
            decode(response("rename", "renmae", source="report", name="final"),
                   "renmae reporr to final")

    def test_implied_goal_without_a_fixed_action_verb(self):
        self.planner.understand.return_value = response("move", "live in", source="report", folder="backup")
        self.assertIn('move "report" to "backup"', self.route("I'd like report to live in backup"))
        self.execute.assert_not_called()
        self.assertEqual(self.route("accept plan"), "ok")

    def test_implied_goal_cannot_propose_unsupported_destructive_action(self):
        with self.assertRaises(ValueError):
            decode(response("delete", "live in", source="report"),
                   "I'd like report to live in backup")

    def test_semantic_merge_uses_only_verified_group(self):
        from pypdf import PdfWriter, PdfReader
        files = [self.root / "first.pdf", self.root / "second.pdf"]
        for path in files:
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.write(path)
        self.context._remember_search([str(path) for path in files])
        self.confirm.return_value = "y"
        self.planner.understand.return_value = response("merge_selection", "together", selection="those PDFs", output="combined.pdf")
        self.assertIn('merge those pdfs save as "combined.pdf"', self.route("Could you put those PDFs together as combined.pdf?"))
        self.assertFalse((self.root / "combined.pdf").exists())
        self.assertIn("Saved:", self.route("accept plan"))
        self.assertEqual(len(PdfReader(self.root / "combined.pdf").pages), 2)
        self.confirm.assert_called_once()

    def test_semantic_merge_does_not_assume_a_group(self):
        self.planner.understand.return_value = response("merge_selection", "together", selection="those PDFs")
        self.assertIn("accept plan", self.route("Could you put those PDFs together?"))
        self.assertIn("Search for files first", self.route("accept plan"))
        self.confirm.assert_not_called()

    def test_schema_catalog_is_bounded(self):
        self.assertGreaterEqual(len(OPERATIONS), 30)
        self.assertNotIn("shell", OPERATIONS)
        self.assertNotIn("grant_permission", OPERATIONS)


if __name__ == "__main__":
    unittest.main()
