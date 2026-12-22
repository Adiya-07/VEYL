"""Synthetic benchmark uses generated images, not the live desktop."""
import unittest
from unittest.mock import patch
from pathlib import Path

from veyl.screen_benchmark import synthetic_benchmark
from veyl.screen_context import OcrSetup
from veyl.screen_search import TSV_HEADER


class ScreenBenchmarkTests(unittest.TestCase):
    def test_fixture_has_bounded_rounds_and_no_capture(self):
        setup = OcrSetup(Path("tesseract.exe"), (), "eng")
        raw = TSV_HEADER + "\n" + (
            "5\t1\t1\t1\t1\t1\t10\t10\t30\t20\t90\tSave\n"
            "5\t1\t1\t1\t1\t2\t45\t10\t20\t20\t90\tas\n"
            "5\t1\t1\t1\t2\t1\t10\t40\t50\t20\t90\tSettings\n")
        with patch("veyl.screen_benchmark._recognize", return_value=raw) as recognize, \
                patch("veyl.screen_context._capture_primary") as capture:
            results = synthetic_benchmark(setup, rounds=1)
        capture.assert_not_called()
        self.assertEqual(recognize.call_count, 4)
        self.assertEqual([call.args[1].threads for call in recognize.call_args_list], [1, 2, 1, 2])
        self.assertEqual(results["timings"]["full"]["pixels"], 1920 * 1080)
        self.assertEqual(results["timings"]["region"]["pixels"], 960 * 540)

    def test_bad_round_count_rejected(self):
        setup = OcrSetup(Path("tesseract.exe"), (), "eng")
        for rounds in (0, 6, True, 1.5):
            with self.subTest(rounds=rounds), self.assertRaises(ValueError):
                synthetic_benchmark(setup, rounds=rounds)
