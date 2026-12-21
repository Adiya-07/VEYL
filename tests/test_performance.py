"""Bounded telemetry, live-model configuration and safe search optimizations."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from veyl.benchmark import local_benchmark, model_residency, peak_process_memory
from veyl.discovery import SearchQuery, discover as ranked_discover
from veyl.ollama_planner import OllamaPlanner
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.performance import ModelSettings, PerformanceStats, SAMPLE_LIMIT
from veyl.resolver import AmbiguousFile, discover, resolve_unique
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.understanding import OPERATIONS, model_prompt


TEXT = "report needs a new name final"
REPLY = json.dumps({"intent": "rename", "evidence": "new name",
                    "slots": {"source": "report", "name": "final"}})


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.settings = ModelSettings.load({})
        self.planner = OllamaPlanner("test-model", settings=self.settings)

    def route(self, text, **kwargs):
        return route_request(text, planner=self.planner, context=SessionContext(Mock()),
                             apps=Mock(), window_session=Mock(), read_command=Mock(), **kwargs)

    def test_default_config_and_memory_friendly_override(self):
        self.assertEqual(self.settings.keep_alive, 600)
        self.assertEqual(self.settings.num_ctx, 4096)
        self.assertIsNone(self.settings.num_thread)
        settings = ModelSettings.load({"VEYL_OLLAMA_KEEP_ALIVE": "0", "VEYL_OLLAMA_THREADS": "6",
                                       "VEYL_OLLAMA_CONTEXT": "8192"})
        self.assertEqual(settings.keep_alive, 0)
        self.assertEqual(settings.options(), {"temperature": 0, "num_ctx": 8192, "num_thread": 6})

    def test_invalid_config_falls_back_without_blocking_local_commands(self):
        settings = ModelSettings.load({"VEYL_OLLAMA_KEEP_ALIVE": "-1", "VEYL_OLLAMA_THREADS": "999",
                                       "VEYL_OLLAMA_CONTEXT": "2"})
        self.assertEqual(settings.keep_alive, 600)
        self.assertEqual(settings.num_ctx, 4096)
        self.assertIsNone(settings.num_thread)
        self.assertEqual(len(settings.warnings), 3)

    def test_model_uses_config_and_records_only_metrics(self):
        response = {"message": {"content": REPLY}, "load_duration": 15_000_000,
                    "prompt_eval_count": 200, "eval_count": 30}
        with patch("veyl.ollama_planner._chat", return_value=response) as chat:
            self.assertEqual(self.planner.understand(TEXT), REPLY)
            self.assertEqual(self.planner.understand(TEXT), REPLY)
            chat.assert_called_once()
        self.assertEqual(chat.call_args.kwargs["keep_alive"], 600)
        self.assertEqual(chat.call_args.kwargs["options"]["num_ctx"], 4096)
        self.assertEqual(chat.call_args.kwargs["options"]["num_predict"], 350)
        stats = self.planner.performance
        self.assertEqual(stats.cache_hits, 1)
        self.assertEqual(stats.cache_misses, 1)
        self.assertEqual(stats.inference_calls, 1)
        self.assertEqual(stats.model_samples[0]["load_duration"], 15_000_000)
        rendered = stats.describe(self.settings)
        self.assertIn("200 input, 30 output", rendered)
        self.assertNotIn(TEXT, rendered)
        self.assertNotIn(REPLY, repr(stats.model_samples))

    def test_config_change_does_not_reuse_old_interpretation(self):
        response = {"message": {"content": REPLY}}
        with patch("veyl.ollama_planner._chat", return_value=response) as chat:
            self.planner.understand(TEXT)
            self.planner.settings = ModelSettings(num_ctx=8192)
            self.planner.understand(TEXT)
        self.assertEqual(chat.call_count, 2)

    def test_typed_response_and_error_are_counted(self):
        stats = self.planner.performance
        stats.model_result(.2, SimpleNamespace(eval_count=42, eval_duration=25))
        self.assertEqual(stats.model_samples[0]["eval_count"], 42)
        with patch("veyl.ollama_planner._chat", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):
                self.planner.understand(TEXT)
        self.assertEqual(stats.inference_calls, 2)
        self.assertEqual(stats.inference_errors, 1)
        self.assertEqual(len(stats.model_samples), 1)

    def test_no_startup_model_call_or_eager_tool_schema(self):
        with patch("veyl.ollama_planner._chat") as chat, \
                patch("veyl.ollama_planner._generate") as generate, \
                patch("veyl.ollama_planner.ollama_tool_schemas", return_value=[]) as schemas:
            planner = OllamaPlanner("test-model", settings=self.settings)
            schemas.assert_not_called()
            self.assertEqual(planner.tools, [])
            self.assertEqual(planner.tools, [])
            schemas.assert_called_once()
            chat.assert_not_called()
            generate.assert_not_called()

    def test_warm_up_is_explicit_and_status_does_not_call_model(self):
        with patch("veyl.ollama_planner._generate", return_value={"load_duration": 100}) as warm, \
                patch("veyl.ollama_planner._chat") as chat:
            self.assertIn("VEYL performance", self.route("performance status"))
            warm.assert_not_called()
            self.assertIn("warm-up completed", self.route("warm up model"))
            self.assertIn("Explicit warm-ups: 1", self.route("performance status"))
            self.assertEqual(warm.call_args.kwargs["prompt"], "")
            self.assertEqual(warm.call_args.kwargs["keep_alive"], 600)
            self.assertEqual(self.planner.performance.inference_calls, 0)
            self.planner.settings = ModelSettings(keep_alive=0)
            self.assertIn("disabled", self.route("warm up ollama"))
            warm.assert_called_once()
            chat.assert_not_called()

    def test_metrics_are_bounded_and_resettable(self):
        stats = self.planner.performance
        for _ in range(SAMPLE_LIMIT + 5):
            stats.route_result(.001, False)
            stats.model_result(.5, {"eval_count": 3})
        self.assertEqual(len(stats.route_samples), SAMPLE_LIMIT)
        self.assertEqual(len(stats.model_samples), SAMPLE_LIMIT)
        self.assertEqual(stats.local_routes, SAMPLE_LIMIT + 5)
        self.assertIn("reset", self.route("performance reset"))
        self.assertEqual(stats.inference_calls, 0)
        self.assertFalse(stats.model_samples)
        self.assertFalse(stats.route_samples)

    def test_route_counts_inference_and_local_without_recording_text(self):
        with patch("veyl.ollama_planner._chat", return_value={"message": {"content": REPLY}}) as chat, \
                patch("veyl.router.run_app_command", return_value=None), \
                patch("veyl.router.run_discovery_command", return_value=None), \
                patch("veyl.router.run_archive_command", return_value=None), \
                patch("veyl.router.run_image_command", return_value=None), \
                patch("veyl.router.run_media_command", return_value=None), \
                patch("veyl.router.run_conversion_command", return_value=None), \
                patch("veyl.router.run_pdf_command", return_value=None), \
                patch("veyl.router.run_file_intent", return_value=None), \
                patch("veyl.router.run_fast_command", return_value=None), \
                patch("veyl.router.run_local_intent", return_value=None):
            self.assertIn("No action taken", self.route("do not rename report"))
            self.assertIn("accept plan", self.route(TEXT))
            self.assertIn("accept plan", self.route(TEXT))
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.planner.performance.model_routes, 1)
        self.assertEqual(self.planner.performance.local_routes, 2)

    def test_full_prompt_compatibility_profile_and_cache_isolation(self):
        settings = ModelSettings.load({"VEYL_OLLAMA_PROMPT": "full"})
        self.assertFalse(settings.compact_prompt)
        response = {"message": {"content": REPLY}}
        with patch("veyl.ollama_planner._chat", return_value=response) as chat:
            self.planner.understand(TEXT)
            self.planner.settings = settings
            self.planner.understand(TEXT)
        self.assertEqual(chat.call_count, 2)
        prompts = [call.kwargs["messages"][0]["content"] for call in chat.call_args_list]
        self.assertEqual(prompts, [model_prompt(), model_prompt(False)])
        self.assertGreater(len(prompts[1]), len(prompts[0]))

    def test_compact_prompt_still_lists_all_operations_and_fields(self):
        prompt = model_prompt()
        self.assertIs(prompt, model_prompt())
        self.assertLess(len(prompt), 3000)
        for name, op in OPERATIONS.items():
            expected = f"{name}({','.join(op.required)})"
            if op.optional:
                expected += f" [{','.join(op.optional)}]"
            self.assertIn(expected, prompt)

    def test_model_residency_only_reports_requested_model(self):
        running = {"models": [
            {"model": "unrelated:latest", "size": 999},
            {"name": "test-model:latest", "size": 1024, "size_vram": 512,
             "context_length": 4096, "digest": "not retained"},
        ]}
        self.assertEqual(model_residency("test-model", lambda: running),
                         {"status": "loaded", "size": 1024, "size_vram": 512, "context_length": 4096})
        self.assertEqual(model_residency("not-running", lambda: running), {"status": "not_loaded"})
        self.assertEqual(model_residency("test-model", Mock(side_effect=OSError()))["status"], "unavailable")

    def test_disposable_benchmark(self):
        result = local_benchmark(20, 1)
        self.assertEqual(result["fixture_files"], 21)
        for name in ("exact_filename", "fuzzy_filename", "typed_discovery"):
            self.assertGreaterEqual(result[name]["median_ms"], 0)
        with self.assertRaises(ValueError):
            local_benchmark(4001, 1)
        memory = peak_process_memory()
        self.assertTrue(memory is None or memory > 0)


class SearchPerformanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        for i in range(100):
            (self.root / f"unrelated{i}.dat").touch()
        self.report = self.root / "report.txt"
        self.report.write_text("insurance")

    def test_exact_uses_no_fuzzy_matching_and_checks_only_candidates(self):
        with patch("veyl.resolver.SequenceMatcher", side_effect=AssertionError("unnecessary fuzzy work")), \
                patch.object(self.policy, "check", wraps=self.policy.check) as checks:
            self.assertEqual(resolve_unique("report", self.policy, self.root), self.report)
            self.assertLess(checks.call_count, 10)

    def test_still_detects_new_duplicate_and_revoked_permission(self):
        self.assertEqual(resolve_unique("report", self.policy, self.root), self.report)
        other = self.root / "report.pdf"
        other.touch()
        with self.assertRaises(AmbiguousFile):
            resolve_unique("report", self.policy, self.root)
        self.policy.rules[str(self.report)] = "blocked"
        self.assertEqual(resolve_unique("report", self.policy, self.root), other)
        self.policy.rules[str(other)] = "blocked"
        matches, suggestions = discover("report", self.policy, self.root)
        self.assertFalse(matches)
        self.assertNotIn(other, suggestions)
        self.assertNotIn(self.report, suggestions)

    def test_exhausted_bound_never_returns_partial_unique_match(self):
        with self.assertRaisesRegex(PathDenied, "limit"):
            discover("report", self.policy, self.root, limit=5)

    def test_fuzzy_suggestions_are_still_validated(self):
        self.assertIn(self.report, discover("repor", self.policy, self.root)[1])
        self.policy.rules[str(self.report)] = "blocked"
        self.assertNotIn(self.report, discover("repor", self.policy, self.root)[1])

    def test_typed_discovery_prefilters_unrelated_files(self):
        with patch.object(self.policy, "check", wraps=self.policy.check) as checks:
            results = ranked_discover(SearchQuery(kind="txt"), self.policy, self.root)
            self.assertEqual([hit.path for hit in results.hits], [self.report])
            self.assertEqual(results.scanned, 101)
            self.assertLess(checks.call_count, 12)

    def test_symlinks_and_hardlinks_do_not_become_candidates(self):
        link = self.root / "alias.txt"
        try:
            link.symlink_to(self.report)
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertEqual(discover("alias", self.policy, self.root)[0], [])
        try:
            os.link(self.report, self.root / "hard.txt")
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertFalse(discover("hard", self.policy, self.root)[0])
            self.assertFalse(discover("report", self.policy, self.root)[0])


if __name__ == "__main__":
    unittest.main()
