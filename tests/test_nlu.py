"""Conversational routing and adversarial intent grounding."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.nlu import parse_intent, parse_pdf_intent, is_negated
from veyl.semantic import decode_intent, run_local_intent, run_semantic
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.session import SessionContext
from veyl.pdf_commands import run_pdf_command
from veyl.app_commands import run_app_command
from veyl.conversion_commands import run_conversion_command


class NluTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "demo.txt"
        self.source.write_text("data")
        self.folder = self.root / "backup"
        self.folder.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        policy = patch.object(AccessPolicy, "load", return_value=self.policy)
        policy.start()
        self.addCleanup(policy.stop)
        self.execute = Mock(return_value={"result": "ok"})
        self.read = Mock()
        self.context = SessionContext(executor=self.execute)

    def local(self, text):
        return run_local_intent(text, self.read, self.policy, self.root,
                                self.execute, self.context)

    def model(self, text, intent, target="", destination=""):
        classify = Mock(return_value=json.dumps(dict(intent=intent, target=target,
                                                      destination=destination)))
        result = run_semantic(text, classify, self.read, self.policy, self.root,
                              self.execute, self.context)
        return result, classify

    def test_informal_local_operations(self):
        variants = [
            ("yo change demo.txt name to study.txt pls", "rename_file",
             {"source": str(self.source), "new_name": "study.txt"}),
            ("could you shift demo.txt into backup real quick?", "move_file",
             {"source": str(self.source), "destination_folder": str(self.folder)}),
            ("bro make a copy of demo.txt in backup please", "copy_file",
             {"source": str(self.source), "destination_folder": str(self.folder)}),
            ("get rid of demo.txt", "delete_file", {"path": str(self.source)}),
            ("send demo.txt to recycle bin", "delete_file", {"path": str(self.source)}),
            ("make a folder named Project for me", "create_folder", {"path": str(self.root / "Project")}),
            ('make a file called "my  notes.txt" pls.', "create_file",
             {"path": str(self.root / "my  notes.txt")}),
            ("show me what's in backup", "list_directory", {"directory": str(self.folder)}),
            ("show me all PDFs", "search_files",
             {"pattern": "*.pdf", "directory": str(self.root), "recursive": True}),
            ("find all txt files inside backup", "search_files",
             {"pattern": "*.txt", "directory": str(self.folder), "recursive": True}),
        ]
        for text, name, args in variants:
            with self.subTest(text=text):
                self.execute.reset_mock()
                self.assertEqual(self.local(text), "ok")
                self.execute.assert_called_once_with(name, args)

    def test_quote_preservation_and_negation(self):
        path = self.root / "not and never.txt"
        path.write_text("data")
        self.assertFalse(is_negated('please  copy "not and never.txt" into backup'))
        self.assertEqual(self.local('please  copy "not and never.txt" into backup'), "ok")
        self.execute.assert_called_once_with("copy_file", {"source": str(path),
                                                          "destination_folder": str(self.folder)})
        self.execute.reset_mock()
        self.assertTrue(is_negated('don’t copy "not and never.txt" into backup'))
        self.assertIsNone(self.local('don’t copy "not and never.txt" into backup'))
        self.execute.assert_not_called()

    def test_informal_reference_and_stale_file(self):
        self.context.remember(self.source)
        self.assertEqual(self.local("yo could you put that file into backup real quick"), "ok")
        self.execute.assert_called_once_with("move_file", {"source": str(self.source),
                                                            "destination_folder": str(self.folder)})
        self.execute.reset_mock()
        self.source.write_text("changed since selection")
        self.assertIn("changed", self.local("copy that one to backup"))
        self.execute.assert_not_called()

    def test_locate_unique_file_remembers_and_duplicate_clears(self):
        path = self.folder / "my notes.txt"
        path.write_text("notes")
        self.assertEqual(self.local('where is "my notes.txt"?'), str(path))
        self.assertEqual(self.context.resolve(), path)
        (self.root / path.name).write_text("other")
        self.assertIn("Multiple matches", self.local('where is "my notes.txt"?'))
        self.assertIn("No unambiguous", self.local("delete it"))
        self.execute.assert_not_called()

    def test_extended_model_agreement(self):
        text = "I need demo.txt moved to backup"
        self.assertIsNone(parse_intent(text))
        result, classify = self.model(text, "move", "demo.txt", "backup")
        self.assertEqual(result, "ok")
        classify.assert_called_once_with(text)
        self.execute.assert_called_once_with("move_file", {"source": str(self.source),
                                                            "destination_folder": str(self.folder)})

    def test_wrong_model_action_or_slots_rejected(self):
        for intent, target, destination in (("delete", "demo.txt", ""),
                                            ("copy", "demo.txt", "backup"),
                                            ("move", "backup", "demo.txt"),
                                            ("move", "DEMO.txt", "backup")):
            with self.subTest(intent=intent, target=target):
                result, classify = self.model("I need demo.txt moved to backup", intent, target, destination)
                self.assertIn("does not match", result)
                classify.assert_called_once()
                self.execute.assert_not_called()

    def test_questions_compound_negation_and_ambiguous_requests(self):
        for text in ("how do I delete demo.txt?", "should I delete demo.txt",
                     "delete demo.txt?", "delete demo.txt and rename backup",
                     "if demo.txt exists delete it", "delete both files",
                     "rename demo.txt to study.txt or notes.txt",
                     'delete "it"', "don’t delete demo.txt", "hold off deleting demo.txt",
                     "create a file with some text"):
            with self.subTest(text=text):
                self.assertIsNone(self.local(text))
                _, classify = self.model(text, "delete", "demo.txt")
                classify.assert_not_called()
                self.execute.assert_not_called()

    def test_duplicate_json_keys_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            decode_intent('{"intent":"copy","intent":"delete","target":"demo.txt","destination":""}',
                          "delete demo.txt")

    def test_blocked_destination_still_refused(self):
        self.policy.rules[str(self.folder)] = "blocked"
        self.assertIn("blocks", self.local("bro copy demo.txt into backup"))
        self.execute.assert_not_called()

    def test_pdf_ordinal_and_direction_grounding(self):
        self.assertEqual(parse_pdf_intent("rotate the 3rd page of report.pdf left"),
                         {"intent": "pdf_rotate", "target": "report.pdf", "page": 3, "angle": 270})
        self.assertEqual(parse_pdf_intent("extract pages 2 through 4 from report.pdf"),
                         {"intent": "pdf_extract", "target": "report.pdf", "start": 2, "end": 4})

    def test_wrong_pdf_number_direction_and_action_rejected(self):
        self.context.remember(self.source)
        for data in ({"intent": "pdf_rotate", "target": "it", "page": 1, "angle": 90},
                     {"intent": "pdf_rotate", "target": "it", "page": 2, "angle": 270},
                     {"intent": "pdf_remove", "target": "it", "page": 2},
                     {"intent": "pdf_rotate", "target": "it", "page": 2.0, "angle": 90}):
            with self.subTest(data=data):
                result = run_pdf_command("turn the second page sideways clockwise",
                                         self.execute, self.context, self.policy, self.root,
                                         classify=lambda _: json.dumps(data))
                self.assertIn("clarify", result)
                self.execute.assert_not_called()

    def test_pdf_informational_question_never_reaches_model(self):
        classify = Mock()
        result = run_pdf_command("what happens if I remove the second page?",
                                 self.execute, self.context, self.policy, self.root, classify=classify)
        self.assertIn("clarify", result)
        classify.assert_not_called()
        self.execute.assert_not_called()

    def test_app_hypothetical_never_reaches_model(self):
        controller = Mock()
        classify = Mock()
        with patch("veyl.app_commands.registered_names", return_value=()):
            self.assertIsNone(run_app_command("what happens if I open notepad",
                                              controller, classify=classify))
        classify.assert_not_called()
        controller.open.assert_not_called()

    def test_conversion_hypothetical_never_reaches_model(self):
        classify = Mock()
        self.assertIsNone(run_conversion_command("if I need photo.png as jpg",
                                                  classify=classify))
        classify.assert_not_called()

    def test_gui_conversational_route_avoids_model(self):
        from veyl.window import VeylWindow
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = self.context
        gui.apps = Mock()
        gui.window_session = Mock()
        gui.planner = Mock()
        gui.confirm = Mock()
        self.context.remember(self.source)
        with patch("veyl.semantic.DEFAULT_WORKSPACE", self.root):
            self.assertEqual(gui.run("bro could you put that file into backup real quick"), "ok")
        self.execute.assert_called_once_with("move_file", {"source": str(self.source),
                                                            "destination_folder": str(self.folder)})
        gui.planner.classify.assert_not_called()
        gui.planner.classify_pdf.assert_not_called()
        gui.planner.classify_conversion.assert_not_called()
        gui.planner.classify_app.assert_not_called()

    def test_local_delete_still_requires_destructive_confirmation(self):
        from veyl.executor import execute_tool_call
        response = Mock(return_value="y")
        with patch("veyl.executor._log"):
            answer = run_local_intent("bro get rid of demo.txt real quick", self.read,
                                      self.policy, self.root, context=self.context,
                                      execute=lambda name, args: execute_tool_call(
                                          name, args, request_user=response))
        self.assertIn("declined", answer)
        self.assertEqual(response.call_args.args[0].action, "delete_file")
        self.assertEqual(self.source.read_text(), "data")

    def test_natural_search_matches_extension_regardless_of_case(self):
        from veyl.tools import search_files
        (self.root / "report.PDF").write_bytes(b"sample")
        self.assertEqual(search_files(str(self.root), "*.pdf"),
                         [str(self.root / "report.PDF")])

    def test_change_extension_without_rename_cue_is_not_rename(self):
        text = "change demo.txt to demo.pdf"
        self.assertIsNone(self.local(text))
        _, classify = self.model(text, "rename", "demo.txt", "demo.pdf")
        classify.assert_not_called()
        self.execute.assert_not_called()

    def test_cli_conversational_route_avoids_model(self):
        from veyl import main
        self.context.remember(self.source)
        commands = ["bro could you put that file into backup real quick", "quit"]
        with patch.object(main, "SessionContext", return_value=self.context), \
             patch.object(main, "OllamaPlanner") as planner, \
             patch.object(main, "cleanup_expired"), \
             patch.object(main, "handle_permission", return_value=False), \
             patch.object(main, "handle_recovery", return_value=False), \
             patch.object(main, "handle_undo", return_value=False), \
             patch("veyl.semantic.DEFAULT_WORKSPACE", self.root), \
             patch("builtins.input", side_effect=commands), patch("builtins.print"):
            main.main()
        self.execute.assert_called_once_with("move_file", {"source": str(self.source),
                                                            "destination_folder": str(self.folder)})
        planner.return_value.classify.assert_not_called()
        planner.return_value.classify_pdf.assert_not_called()
        planner.return_value.classify_conversion.assert_not_called()
        planner.return_value.classify_app.assert_not_called()

    def test_model_mismatch_drops_stale_mutation_reference(self):
        self.context.remember(self.source)
        result, _ = self.model("I need demo.txt moved to backup", "delete", "demo.txt")
        self.assertIn("does not match", result)
        self.assertIsNone(self.context.path)
        self.execute.assert_not_called()
