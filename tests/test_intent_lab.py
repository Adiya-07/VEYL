"""The experimental classifiers may propose intent labels, never actions."""
import importlib.util
import math
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from veyl.intent_corpus import HOLDOUT, REFERENCES
from veyl.intent_lab import (IntentLab, MiniLMBackend, benchmark, blocked_reason,
                             inspect, normalize, reference_rows)


class IntentLabTests(unittest.TestCase):
    def lab(self):
        backend = Mock()
        lab = IntentLab(backend_factory=lambda phrases: backend)
        return lab, backend

    def test_intent_corpus_has_separate_reference_and_holdout_phrases(self):
        references = {phrase.casefold() for _, phrase in reference_rows()}
        test = {phrase.casefold() for _, phrase in HOLDOUT}
        self.assertEqual(len(test), len(HOLDOUT))
        self.assertTrue(references.isdisjoint(test))
        self.assertEqual(set(REFERENCES), {label for label, _ in HOLDOUT})

    def test_literals_are_masked_for_similarity_not_used_as_commands(self):
        self.assertEqual(normalize('copy "Private Name.docx" to "Bank Records"'),
                         "copy literal to literal")
        self.assertEqual(normalize("copy final.pdf to Backup"), "copy filename to backup")

    def test_disallowed_requests_never_call_similarity(self):
        lab, backend = self.lab()
        for phrase in ("don't delete a.txt", "copy a.txt then delete it", "how do I delete a.txt",
                       "delete everything", "allow permission", "run powershell", "delete a.txt; whoami",
                       "create a file containing hello", "if needed delete a.txt", "", "a" * 1201):
            with self.subTest(phrase=phrase):
                self.assertTrue(blocked_reason(phrase))
                self.assertIsNone(lab.predict(phrase).intent)
                backend.similarities.assert_not_called()

    def test_known_candidate_is_label_only_and_distinct_from_execution(self):
        lab, backend = self.lab()
        backend.similarities.return_value = [0.8 if label == "copy" else 0.1 for label in lab.labels]
        reply = inspect(lab, "I could use a duplicate of lecture.pdf")
        self.assertEqual(reply["intent"], "copy")
        self.assertEqual(reply["stage"], "lexical")
        self.assertIn("no action taken", reply["note"].lower())
        self.assertNotIn("path", reply)
        self.assertNotIn("command", reply)
        backend.similarities.assert_called_once_with("i could use a duplicate of filename")

    def test_regex_match_does_not_invoke_middle_layer(self):
        lab, backend = self.lab()
        self.assertEqual(inspect(lab, "rename final.pdf to old")["intent"], "rename")
        backend.similarities.assert_not_called()

    def test_low_margin_or_weak_similarity_abstains(self):
        lab, backend = self.lab()
        backend.similarities.return_value = [0.70 if label == "copy" else 0.69 if label == "move" else 0.1
                                            for label in lab.labels]
        self.assertIsNone(lab.predict("look after lecture.pdf").intent)
        self.assertIn("ambiguous", lab.predict("look after lecture.pdf").reason)
        backend.similarities.return_value = [0.2 if label == "copy" else 0.0 for label in lab.labels]
        self.assertIn("weak", lab.predict("look after lecture.pdf").reason)

    def test_abstain_label_wins_and_invalid_scores_fail_closed(self):
        lab, backend = self.lab()
        backend.similarities.return_value = [0.9 if label == "abstain" else 0.1 for label in lab.labels]
        self.assertIsNone(lab.predict("hello there").intent)
        for scores in ([math.nan] * len(lab.labels), [1.5] * len(lab.labels), [], None):
            backend.similarities.return_value = scores
            self.assertIsNone(lab.predict("hello there").intent)
        backend.similarities.side_effect = RuntimeError("backend error")
        self.assertIsNone(lab.predict("hello there").intent)

    def test_benchmark_counts_wrong_proposals_separately_from_abstention(self):
        lab, backend = self.lab()
        backend.similarities.return_value = [0.9 if label == "copy" else 0.1 for label in lab.labels]
        data = benchmark(lab, details=True)
        self.assertEqual(data["held_out_cases"], len(HOLDOUT))
        self.assertEqual(data["regex"]["positive_cases"], 54)
        self.assertEqual(data["regex"]["negative_cases"], 20)
        self.assertGreater(data["hybrid"]["wrong_intents"], 0)
        self.assertGreater(data["hybrid"]["unwanted_candidates"], 0)
        self.assertEqual(data["hybrid"]["positive_cases"],
                         sum(data["hybrid"][key] for key in ("correct_intents", "wrong_intents", "abstained_positive")))

    def test_minilm_requires_explicit_existing_model_directory(self):
        with self.assertRaisesRegex(ValueError, "downloaded"):
            MiniLMBackend(["example"], None)

    def test_minilm_adapter_uses_cpu_and_local_only_without_remote_code(self):
        # Verify adapter configuration without downloading or loading weights.
        constructor = Mock()
        fake = types.ModuleType("sentence_transformers")
        fake.SentenceTransformer = constructor
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(sys.modules, {"sentence_transformers": fake}):
                MiniLMBackend(["example"], tmp)
            constructor.assert_called_once_with(str(Path(tmp).resolve()), device="cpu",
                                                local_files_only=True, trust_remote_code=False)
            constructor.return_value.encode.assert_called_once_with(
                ["example"], normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)

    @unittest.skipUnless(importlib.util.find_spec("sklearn"), "optional lexical backend not installed")
    def test_actual_lexical_backend_improves_heldout_coverage(self):
        lab = IntentLab()
        data = benchmark(lab)
        self.assertGreater(data["hybrid"]["correct_intents"], data["regex"]["correct_intents"])
        self.assertGreater(data["new_correct_intents"], 0)
        self.assertEqual(data["hybrid"]["unwanted_candidates"], 0)
        # This is a preview-only experiment, not an accuracy or safety claim.


if __name__ == "__main__":
    unittest.main()
