"""Pure OCR location validation and crop coordinate geometry."""
import unittest
from unittest.mock import patch

from veyl.path_policy import PathDenied
from veyl.screen_search import MAX_MATCHES, TSV_HEADER, ScreenRegion, locate_text, query_tokens


def row(text, *, number=1, block=1, line=1, x=10, y=20, width=30, height=10, confidence=90):
    return "\t".join(map(str, (5, 1, block, 1, line, number, x, y, width, height, confidence, text)))


def tsv(*rows):
    return "\n".join((TSV_HEADER, *rows)) + "\n"


class ScreenRegionTests(unittest.TestCase):
    def test_named_regions_cover_odd_dimensions(self):
        size = (101, 81)
        self.assertEqual(ScreenRegion("left").bounds(size), (0, 0, 50, 81))
        self.assertEqual(ScreenRegion("right").bounds(size), (50, 0, 101, 81))
        self.assertEqual(ScreenRegion("top").bounds(size), (0, 0, 101, 40))
        self.assertEqual(ScreenRegion("bottom").bounds(size), (0, 40, 101, 81))
        self.assertEqual(ScreenRegion("center").bounds(size), (25, 20, 76, 61))
        self.assertEqual(ScreenRegion().bounds(size), (0, 0, 101, 81))

    def test_invalid_region_coordinates(self):
        for box in ((-1, 0, 50, 50), (0, 0, 0, 50), (0, 0, 20000, 50),
                    (False, 0, 50, 50), (0, 0, 50), (0, 0, 15, 50)):
            with self.subTest(box=box), self.assertRaises(PathDenied):
                ScreenRegion("region", box)
        with self.assertRaises(PathDenied):
            ScreenRegion("region", (10, 10, 100, 100)).bounds((100, 100))
        with self.assertRaises(PathDenied):
            ScreenRegion("unsupported")
        with self.assertRaises(PathDenied):
            ScreenRegion("full", (0, 0, 100, 100))

    def test_custom_region_is_not_clipped(self):
        self.assertEqual(ScreenRegion("region", (40, 20, 70, 80)).bounds((200, 100)),
                         (40, 20, 110, 100))


class ScreenLocationTests(unittest.TestCase):
    def locate(self, raw, query="save as"):
        return locate_text(raw, query, (100, 100), (200, 100, 400, 300))

    def test_literal_phrase_and_scaled_bounding_box(self):
        raw = tsv(row("SAVE,", confidence=91),
                  row("As", number=2, x=50, width=15, confidence=84))
        matches, total = self.locate(raw)
        self.assertEqual(total, 1)
        self.assertEqual(matches[0].box, (220, 140, 330, 160))
        self.assertEqual(matches[0].confidence, 84)

    def test_no_substring_cross_line_cross_block_or_gap_matches(self):
        for rows in ((row("Autosave"), row("as", number=2)),
                     (row("save"), row("as", line=2)),
                     (row("save"), row("as", block=2)),
                     (row("save"), row("as", number=3)),
                     (row("save"), row("secret", number=2), row("as", number=3))):
            with self.subTest(rows=rows):
                self.assertEqual(self.locate(tsv(*rows)), ([], 0))

    def test_unicode_casefold_and_punctuation(self):
        self.assertEqual(self.locate(tsv(row("Straße!")), "STRASSE")[1], 1)
        self.assertEqual(self.locate(tsv(row("settings")), "setting")[1], 0)

    def test_fractional_scaling_uses_outward_rounding(self):
        matches, _ = locate_text(tsv(row("A", x=1, y=1, width=2, height=2)),
                                 "a", (5, 5), (10, 20, 17, 27))
        self.assertEqual(matches[0].box, (11, 21, 15, 25))

    def test_multiple_matches_bounded(self):
        matches, total = self.locate(tsv(*(row("save", line=i+1) for i in range(32))), "save")
        self.assertEqual(total, 32)
        self.assertEqual(len(matches), MAX_MATCHES)

    def test_bad_header_or_word_data_rejected(self):
        invalid = ["private unrelated text", tsv(row("save", x=-1)), tsv(row("save", width=100)),
                   tsv(row("save", confidence="nan")), tsv(row("save", confidence=-1)),
                   tsv(row("save", confidence=101)), tsv(row("save"), row("as")),
                   tsv(row("secret\x1b")), tsv(row("save\tprivate")),
                   tsv(row("save", number=0)), tsv("5\tbad")]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(PathDenied):
                self.locate(raw)

    def test_empty_word_table(self):
        self.assertEqual(self.locate(tsv()), ([], 0))

    def test_limits_on_rows_and_words(self):
        with patch("veyl.screen_search.MAX_TSV_ROWS", 2), self.assertRaises(PathDenied):
            self.locate(tsv(row("save"), row("as", number=2)))
        with patch("veyl.screen_search.MAX_WORDS", 1), self.assertRaises(PathDenied):
            self.locate(tsv(row("save"), row("as", number=2)))

    def test_query_validation(self):
        for query in ("", " ", "!", "x"*121, "a "*13, "a\nsecret", "a\u202e"):
            with self.subTest(query=query), self.assertRaises(PathDenied):
                query_tokens(query)
        self.assertEqual(query_tokens(" Save AS! "), ("save", "as"))
