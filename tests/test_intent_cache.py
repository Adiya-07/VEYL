"""Only validated, exact request interpretations are cached in RAM."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from veyl.ollama_planner import OllamaPlanner, CACHE_LIMIT, CACHE_SECONDS
from veyl.path_policy import AccessPolicy
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.memory import MemoryStore


def rename(source, dest="final"):
    return json.dumps({"intent": "rename", "evidence": "new name",
                       "slots": {"source": source, "name": dest}})


class IntentCacheTests(unittest.TestCase):
    def setUp(self):
        self.planner = OllamaPlanner("test-model")
        self.text = "report needs a new name final"
        self.answer = rename("report")
        self.model = Mock(return_value=self.answer)
        self.planner._classify = self.model

    def test_exact_valid_repetition_avoids_model_call(self):
        self.assertEqual(self.planner.understand(self.text), self.answer)
        self.assertEqual(self.planner.understand(self.text), self.answer)
        self.model.assert_called_once()
        self.assertEqual(len(self.planner._understanding_cache), 1)

    def test_different_text_and_model_are_not_reused(self):
        self.planner.understand(self.text)
        self.model.return_value = rename("REPORT")
        self.planner.understand("REPORT needs a new name final")
        self.planner.model = "other-model"
        self.model.return_value = self.answer
        self.planner.understand(self.text)
        self.assertEqual(self.model.call_count, 3)

    def test_cache_expiration_does_not_extend_on_hit(self):
        with patch("veyl.ollama_planner.monotonic", return_value=10):
            self.planner.understand(self.text)
        with patch("veyl.ollama_planner.monotonic", return_value=10+CACHE_SECONDS-1):
            self.planner.understand(self.text)
        with patch("veyl.ollama_planner.monotonic", return_value=10+CACHE_SECONDS+1):
            self.planner.understand(self.text)
        self.assertEqual(self.model.call_count, 2)

    def test_bad_or_incomplete_interpretations_not_cached(self):
        for raw in ("bad JSON", rename("invented"),
                    '{"intent":"rename","evidence":"new name","slots":{"source":"report"}}',
                    '{"intent":"clarify","evidence":"","slots":{}}'):
            with self.subTest(raw=raw):
                self.model.reset_mock()
                self.model.return_value = raw
                self.planner.understand("report needs a new name")
                self.planner.understand("report needs a new name")
                self.assertEqual(self.model.call_count, 2)
                self.assertFalse(self.planner._understanding_cache)

    def test_cache_bounded_and_oldest_evicted(self):
        for i in range(CACHE_LIMIT+3):
            source = f"report{i}"
            self.model.return_value = rename(source)
            self.planner.understand(f"{source} needs a new name final")
        self.assertEqual(len(self.planner._understanding_cache), CACHE_LIMIT)
        self.model.return_value = rename("report0")
        self.planner.understand("report0 needs a new name final")
        self.assertEqual(self.model.call_count, CACHE_LIMIT+4)

    def test_cache_cleared_and_not_shared_between_instances(self):
        self.planner.understand(self.text)
        self.planner.clear_understanding_cache()
        self.planner.understand(self.text)
        other = OllamaPlanner("test-model")
        other._classify = self.model
        other.understand(self.text)
        self.assertEqual(self.model.call_count, 3)

    def test_unsafe_input_never_reaches_model_or_cache(self):
        for text in ("don't rename report", "if report exists rename it",
                     "rename report then delete it"):
            with self.assertRaises(ValueError):
                self.planner.understand(text)
        self.model.assert_not_called()

    def test_cached_interpretation_requires_review_and_fresh_permissions(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        report = root / "report.txt"
        report.write_text("test")
        policy = AccessPolicy({str(root): "read_write"})
        context = SessionContext(Mock(return_value={"result": "ok"}),
                                 memory=MemoryStore(root / "memory.sqlite3"))
        def route(text):
            candidate = context.handle(text)
            if candidate is not None:
                return candidate
            return route_request(text, planner=self.planner, context=context,
                                 apps=Mock(), window_session=Mock(), read_command=Mock())
        with patch.object(AccessPolicy, "load", return_value=policy), \
             patch("veyl.language.DEFAULT_WORKSPACE", root), \
             patch("veyl.semantic.DEFAULT_WORKSPACE", root):
            self.assertIn("accept plan", route(self.text))
            self.assertIn("cancelled", route("cancel"))
            self.assertIn("accept plan", route(self.text))
            context.executor.assert_not_called()
            policy.rules[str(report)] = "blocked"
            reply = route("accept plan")
            self.assertTrue("not found" in reply or "blocked" in reply.lower(), reply)
            context.executor.assert_not_called()
        self.model.assert_called_once()


if __name__ == "__main__":
    unittest.main()
