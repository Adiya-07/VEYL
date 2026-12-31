import json
from unittest import TestCase
from unittest.mock import patch

from veyl.benchmark import LANGUAGE_CASES, language_benchmark


class LanguageMeasurement(TestCase):
    def test_all_targets_are_representable(self):
        def answer(text):
            intent, slots = expected[text]
            return json.dumps(dict(intent=intent or "clarify", evidence=text if intent else "", slots=slots))

        expected = {text: (intent, slots) for text, intent, slots in LANGUAGE_CASES}
        with patch("veyl.ollama_planner.OllamaPlanner.understand", side_effect=answer) as model:
            result = language_benchmark("fixture")
        self.assertEqual(len(expected), result["total"])
        self.assertEqual(model.call_count, len(expected))
        self.assertEqual(result["correct"], len(expected))

    def test_errors_and_unwanted_actions_never_count_as_abstentions(self):
        with patch("veyl.ollama_planner.OllamaPlanner.understand", side_effect=TimeoutError):
            result = language_benchmark("fixture")
        self.assertEqual(result["correct"], 0)
        self.assertIsNone(result["median_correct_ms"])
        self.assertEqual(result["errors"], result["total"])
        raw = '{"intent":"move","evidence":"moved","slots":{"source":"report.pdf","folder":"School"}}'
        with patch("veyl.ollama_planner.OllamaPlanner.understand", return_value=raw):
            result = language_benchmark("fixture")
        self.assertEqual(result["unwanted_proposals"], 1)
        self.assertEqual(result["correct"], 0)
