import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from veyl.path_policy import AccessPolicy
from veyl.session import SessionContext
from veyl.understanding import decode, propose, model_prompt


class BindingTests(TestCase):
    def test_no_example_leaks(self):
        for compact in (True, False):
            self.assertNotIn("vacation.mp4", model_prompt(compact))
            self.assertNotIn("annual report", model_prompt(compact))

    def test_literal_roles(self):
        cases = [
            ("copy", 'duplicate "week one.txt" into "AI Lab"', {"source":"week one.txt","folder":"AI Lab"}),
            ("move", "Please relocate it into Submissions.", {"source":"it","folder":"Submissions"}),
            ("rename", "rename assigment.txt to Paper", {"source":"assigment.txt","name":"Paper"}),
            ("convert", "I need image.png as a jpg", {"source":"image.png","format":"jpg"}),
            ("copy", "copy budget.csv", {"source":"budget.csv"}),
            ("create_file", "make a blank file", {}),
        ]
        for intent, text, expected in cases:
            with self.subTest(text=text):
                result = decode(json.dumps({"intent":intent}), text)
                self.assertEqual(result.values, expected)

    def test_unsafe_and_ambiguous(self):
        for intent, text in [("move", "copy a.txt into Backups"), ("move", "move a.txt b.txt to Work"),
                             ("copy", "copy ../draft.txt to Work"), ("delete", "delete it"),
                             ("copy", "I already made a copy of data.txt"),
                             ("move", "don't move notes.txt into Work")]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                decode(json.dumps({"intent":intent}), text)

    def test_reference_is_verified_before_review_and_acceptance(self):
        root = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.enterContext(patch.object(AccessPolicy, "load", return_value=AccessPolicy({str(root):"read_write"})))
        ctx = SessionContext(Mock(), memory=Mock())
        dispatch = Mock()
        def ask():
            return propose("Please relocate it into Submissions.", lambda _: '{"intent":"move"}', ctx, dispatch)
        ask()
        self.assertIn("source", ctx.language_dialogue.plan.missing)
        path = root / "essay.txt"
        path.write_text("draft")
        ctx.remember(path)
        self.assertIn(str(path), ask())
        path.write_text("changed")
        self.assertIn("changed", ctx.handle("accept plan"))
        dispatch.assert_not_called()

    def test_stage_contract_and_action_lock(self):
        from veyl.ollama_planner import OllamaPlanner
        planner = OllamaPlanner("fixture")
        with patch("veyl.ollama_planner._chat", return_value={"message":{"content":'{"intent":"move"}'}}) as chat:
            text = "Please relocate it into Submissions."
            self.assertEqual(decode(planner.understand(text), text).values["folder"], "Submissions")
            self.assertFalse(chat.call_args.kwargs["format"]["additionalProperties"])
            chat.assert_called_once()
        with patch.object(planner, "_classify", side_effect=['{"intent":"resize_image"}', '{"intent":"delete"}']):
            with self.assertRaisesRegex(ValueError, "changed the action"):
                planner.understand("resize cover.png to 200 pixels")
