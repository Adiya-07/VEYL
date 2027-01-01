import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from veyl import benchmark
from veyl.conversation import engine, semantic_request
from veyl.path_policy import AccessPolicy
from veyl.router import route_request
from veyl.session import SessionContext


class ConversationRouterTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.enterContext(patch.dict(os.environ, VEYL_SEMANTIC="off"))
        self.enterContext(patch.object(AccessPolicy, "load", return_value=AccessPolicy({str(self.root): "read_write"})))
        for module in ("language", "semantic", "pdf_commands", "conversion_commands", "workflows"):
            self.enterContext(patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root))
        self.file = self.root / "draft.txt"
        self.file.write_text("sample")
        self.execute = Mock(return_value={"result": "ok"})
        self.ctx = SessionContext(self.execute)
        self.planner = Mock()
        self.addCleanup(engine.cache_clear)

    def say(self, text):
        result = self.ctx.handle(text)
        if result is not None:
            return result
        return route_request(text, planner=self.planner, context=self.ctx, apps=Mock(),
                             window_session=Mock(), read_command=Mock(), request_user=Mock(return_value=None))

    def test_assignment_does_not_guess_title_or_call_ollama(self):
        for message in ("yo i need an assignment file", "I could use a physics lab document",
                        "hey I'd like a semester project file"):
            self.assertIn("type", self.say(message))
            self.execute.assert_not_called()
            self.say("cancel")
        self.say("yo i need an assignment file")
        self.say("Word and call it AI Assignment")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "AI Assignment.docx")})
        self.planner.understand.assert_not_called()

    def test_verified_reference_correction_and_dispatch(self):
        self.ctx.remember(self.file)
        self.assertIn("name", self.say("rename it"))
        self.assertIn("draft2", self.say("call it draft2"))
        self.assertIn('"final"', self.say("actually call it final"))
        self.execute.assert_not_called()
        self.say("accept plan")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.file), "new_name": "final.txt"})
        self.planner.understand.assert_not_called()

    def test_folder_correction_and_cancellation(self):
        self.ctx.remember(self.file)
        self.assertIn("folder", self.say("copy that document"))
        self.assertIn("Class", self.say("put it in Class"))
        self.assertIn("College", self.say("actually put it in College"))
        self.assertIn("cancel", self.say("never mind"))
        self.execute.assert_not_called()
        self.planner.understand.assert_not_called()

    def test_missing_reference_and_format(self):
        self.assertIn("Which file", self.say("convert it"))
        self.assertIn("format", self.say("draft.txt"))
        self.assertIn("docx", self.say("as docx"))
        self.assertIn("pdf", self.say("actually make it pdf"))
        self.say("cancel")
        self.planner.understand.assert_not_called()
        self.execute.assert_not_called()

    def test_stale_reference_cannot_be_accepted(self):
        self.ctx.remember(self.file)
        self.say("move it")
        self.say("Backup")
        self.file.write_text("changed content")
        self.say("accept plan")
        self.execute.assert_not_called()

    def test_semantic_adapter_review_before_dispatch(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"), patch("veyl.intent_lab.IntentLab") as adapter:
            adapter.return_value.predict.return_value.intent = "copy"
            phrase = "I need a second copy of draft.txt in Class"
            self.assertIn('copy "draft.txt" to "Class"', self.say(phrase))
            self.say("cancel")
            self.say(phrase)
            adapter.assert_called_once()
            self.planner.understand.assert_not_called()
            self.execute.assert_not_called()

    def test_inferred_deletion_and_permission_change_are_never_offered(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"), patch("veyl.intent_lab.IntentLab") as adapter:
            adapter.return_value.predict.return_value.intent = "delete"
            for phrase in ("get rid of draft.txt", "grant access to Downloads", "don't delete it"):
                self.assertIsNone(semantic_request(phrase, self.ctx, self.execute))
            self.assertIsNone(self.ctx.language_dialogue)
            self.execute.assert_not_called()

    def test_optional_encoder_failure_falls_back(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"), patch("veyl.intent_lab.IntentLab", side_effect=ImportError):
            self.planner.understand.return_value = json.dumps({"intent":"clarify","evidence":"","slots":{}})
            self.say("I need a second copy of draft.txt in Class")
            self.planner.understand.assert_called_once()
            self.execute.assert_not_called()

    def test_model_comparison_uses_distinct_models(self):
        with patch.object(benchmark, "live_benchmark", return_value={}) as run, patch("builtins.print"):
            benchmark.main(["--models", "qwen2.5:3b", "qwen3:4b", "qwen2.5:3b"])
            self.assertEqual([c.args[0] for c in run.call_args_list], ["qwen2.5:3b", "qwen3:4b"])

    def test_out_of_scope_explicit_action_never_reinterpreted(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"), patch("veyl.intent_lab.IntentLab") as adapter:
            adapter.return_value.predict.return_value.intent = "rename"
            self.assertIsNone(semantic_request("can you resize scan.png", self.ctx, self.execute))
            adapter.assert_not_called()

    def test_optional_real_minilm(self):
        directory = os.environ.get("VEYL_MINILM_DIR")
        if not directory or not (Path(directory) / "onnx/model_quantized.onnx").is_file():
            self.skipTest("Optional quantized model unavailable")
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"):
            self.assertIn("minilm ready", self.say("semantic status"))
            self.assertIn('copy "draft.txt" to "Class"', self.say("I need a second copy of draft.txt in Class"))
            self.say("cancel")
            self.planner.understand.assert_not_called()
            self.execute.assert_not_called()

    def test_screenshot_replay_with_real_files_and_no_inference(self):
        from veyl.executor import execute_tool_call
        from veyl.permissions import interactive_files
        from docx import Document
        with patch.dict(os.environ, VEYL_CONFIRM_FILES="0"), patch("veyl.executor._log"):
            self.ctx = SessionContext(interactive_files(execute_tool_call))
            self.assertIn("assignemnt", self.say("yo create a file called assignemnt"))
            self.assertIn("ai assignment", self.say("no name it - ai assignment"))
            self.assertEqual(list(self.root.iterdir()), [self.file])
            self.say("Word")
            Document(self.root / "ai assignment.docx")
            self.assertIn("ai=ssignment", self.say("yo i need a file called ai=ssignment"))
            self.say("1")
            self.assertIn("assignment", self.say("yo i need you to create a fike called assignment"))
            self.say("text")
            self.assertEqual({p.name for p in self.root.iterdir()},
                             {"draft.txt", "ai assignment.docx", "ai=ssignment.txt", "assignment.txt"})
            self.assertEqual(self.ctx.resolve(), self.root / "assignment.txt")
            self.assertIn("name", self.say("rename it"))
            self.assertIn('rename it to "final"', self.say("call it final"))
            self.say("cancel")
        self.planner.understand.assert_not_called()

    def test_superseding_draft_and_structural_typos(self):
        for message in ("cretae a file named fike", "make a flie called fike",
                        "I need a documemt titled fike", "I want a file called fike"):
            self.assertIn("'fike'", self.say(message))
        self.execute.assert_not_called()
        self.say("2")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "fike.pdf")})
        self.planner.understand.assert_not_called()

    def test_draft_keeps_folder_expiry_and_cancellation(self):
        folder = self.root / "Backup"
        folder.mkdir()
        self.say("create a file called first in Backup")
        _, expiry = self.ctx.creation_type
        self.assertIn("New Title", self.say("no, actually change its name to New Title"))
        self.assertEqual(self.ctx.creation_type, (folder / "New Title", expiry))
        self.say("whatever")
        self.assertEqual(self.ctx.creation_type, (folder / "New Title", expiry))
        self.say("no")
        self.assertIsNone(self.ctx.creation_type)
        self.say("create a file called next")
        self.say("no don't call it final.txt")
        self.assertIsNone(self.ctx.creation_type)
        self.execute.assert_not_called()
        self.planner.understand.assert_not_called()

    def test_unsafe_or_incomplete_correction_cannot_publish_old_name(self):
        for answer in ("no name it - ../escape", "call it A and delete B", "call it C:\\file"):
            self.say("create a file called original")
            self.say(answer)
            self.say("PDF")
            self.execute.assert_not_called()
            self.say("cancel")

    def test_type_first_and_combined_revisions(self):
        self.say("I need a Word document")
        self.say("no name it - AI Homework")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "AI Homework.docx")})
        self.execute.reset_mock()
        self.say("create a file called old")
        self.say("actually make it a PDF and call it New Name")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "New Name.pdf")})
        self.planner.understand.assert_not_called()

    def test_cross_operation_corrections_preserve_review(self):
        self.ctx.remember(self.file)
        for action, first, second, expected in [
                ("rename it", "test", "no name it - Class Notes", '"Class Notes"'),
                ("copy it", "Work", "nah put it in College", '"College"'),
                ("convert it", "docx", "no make it pdf", "pdf")]:
            self.say(action)
            self.say(first)
            self.assertIn(expected, self.say(second))
            self.say("cancel")
        self.execute.assert_not_called()
        self.planner.understand.assert_not_called()

    def test_embedding_suggestion_reuses_explicit_name_but_requires_review(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"), patch("veyl.intent_lab.IntentLab") as adapter:
            adapter.return_value.predict.return_value.intent = "create_file"
            reply = semantic_request("prepare a blank file called Project=AI", self.ctx, self.execute)
            self.assertIn('"Project=AI"', reply)
            self.assertIn("accept plan", reply)
            self.assertIn('"Class Notes"', self.say("no, name it - Class Notes"))
            self.say("cancel")
            self.execute.assert_not_called()

    def test_benchmark_summary_excludes_wrong_and_failed_plans_from_latency(self):
        cases = [{"first_ms": 1, "expected_plan": False}, {"first_ms": 120, "expected_plan": True},
                 {"expected_plan": False, "error": "TimeoutError"}]
        data = dict(model="test", expected_plans=1, total_cases=3, errors=1, cases=cases)
        result = benchmark.comparison_summary([data])
        self.assertIn("120.0 ms", result)
        self.assertIn("exact plans 1/3", result)
        self.assertIn("errors 1", result)

    def test_real_embedding_creates_reviewable_plan_with_literal_title(self):
        directory = os.environ.get("VEYL_MINILM_DIR")
        if not directory or not (Path(directory) / "onnx/model_quantized.onnx").is_file():
            self.skipTest("Optional quantized model unavailable")
        with patch.dict(os.environ, VEYL_SEMANTIC="minilm"):
            self.assertIn('"Project=AI"', self.say("prepare a blank file called Project=AI"))
            self.execute.assert_not_called()
            self.assertIn("Project=AI", self.say("accept plan"))
            self.execute.assert_not_called()
            self.say("text")
            self.execute.assert_called_once_with("create_file", {"path": str(self.root / "Project=AI.txt")})
            self.planner.understand.assert_not_called()

    def test_incomplete_correction_forgets_superseded_title(self):
        self.say("create a file called old")
        self.assertIn("name", self.say("no name it -"))
        self.assertIn("Revised", self.say("Revised"))
        self.say("pdf")
        self.execute.assert_called_once_with("create_file", {"path": str(self.root / "Revised.pdf")})
        self.planner.understand.assert_not_called()

    def test_auto_fast_does_not_require_model_download(self):
        from veyl.conversation import settings, semantic_status
        with patch.dict(os.environ, VEYL_SEMANTIC="auto", VEYL_MINILM_DIR=str(self.root / "missing")):
            self.assertEqual(settings()[0], "fast")
            self.assertIn("fast ready", semantic_status())

    def test_hybrid_disagreement_cannot_execute_without_chosen_review(self):
        from veyl.intent_lab import Proposal
        with patch.dict(os.environ, VEYL_SEMANTIC="hybrid"), patch(
                "veyl.conversation.predict_candidate", return_value=(
                    Proposal("copy", .7, .2, "candidate"), Proposal("move", .6, .1, "candidate"))):
            self.assertIn("more than one possible action", self.say("can you stash draft.txt under Class"))
            self.execute.assert_not_called()
            self.assertIn('move "draft.txt" to "Class"', self.say("2"))
            self.execute.assert_not_called()
            self.say("cancel")
            self.execute.assert_not_called()
            self.planner.understand.assert_not_called()

    def test_fast_candidate_does_not_steal_content_or_past_action(self):
        with patch.dict(os.environ, VEYL_SEMANTIC="fast"):
            for phrase in ("I already saved a spare copy of draft.txt",
                           "edit the contents of the PDF",
                           "Could you look for documents whose contents mention semester marks?"):
                self.assertIsNone(semantic_request(phrase, self.ctx, self.execute))
            self.assertIsNone(self.ctx.language_dialogue)
            self.execute.assert_not_called()
