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
