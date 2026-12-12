"""Ordered PDF assembly regression tests using standard unittest discovery."""
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from veyl.pdf_assembly import stage_merge, stage_rearrange, stage_split


def pdf(path, widths):
    writer = PdfWriter()
    for width in widths:
        writer.add_blank_page(width=width, height=500)
    writer.write(path)
    return path


def widths(path):
    with path.open("rb") as stream:
        return [page.mediabox.width for page in PdfReader(stream).pages]


class PdfAssemblyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_ordered_assembly(self):
        a = pdf(self.root / "a.pdf", [100, 200])
        b = pdf(self.root / "b.pdf", [300])
        originals = [p.read_bytes() for p in (a, b)]
        merged, left, right, reordered = [self.root / n for n in ("m", "l", "r", "o")]
        stage_merge([b, a], merged)
        self.assertEqual(widths(merged), [300, 100, 200])
        stage_split(merged, left, right, 1)
        self.assertEqual(widths(left), [300])
        self.assertEqual(widths(right), [100, 200])
        stage_rearrange(merged, reordered, [3, 1, 2])
        self.assertEqual(widths(reordered), [200, 300, 100])
        with self.assertRaises(FileExistsError):
            stage_merge([a, b], b)
        self.assertEqual([p.read_bytes() for p in (a, b)], originals)

    def test_invalid_orders_and_split_points(self):
        source = pdf(self.root / "input", [100, 200])
        output = self.root / "out"
        second = self.root / "part2"
        for order in ([1], [1, 1], [0, 2], [True, 2]):
            with self.subTest(order=order):
                with self.assertRaises(ValueError):
                    stage_rearrange(source, output, order)
                self.assertFalse(output.exists())
        for boundary in (0, 2, True):
            with self.subTest(boundary=boundary):
                with self.assertRaises(ValueError):
                    stage_split(source, output, second, boundary)
                self.assertFalse(output.exists())
                self.assertFalse(second.exists())
