import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader

from veyl.images import inspect_image, photos_to_pdf, resize_image
from veyl.path_policy import AccessPolicy


class ImageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        policy = AccessPolicy({str(self.root): "read_write"})
        mock = patch.object(AccessPolicy, "load", return_value=policy)
        mock.start()
        self.addCleanup(mock.stop)

    def make_image(self, name, size):
        path = self.root / name
        with Image.new("RGB", size, "blue") as image:
            image.save(path)
        return path

    def test_photos_to_pdf_preserves_order_and_refuses_overwrite(self):
        first = self.make_image("first.png", (200, 120))
        second = self.make_image("second.jpg", (160, 240))
        items = [inspect_image(second), inspect_image(first)]
        output = self.root / "Photos.pdf"
        photos_to_pdf(items, output)
        with output.open("rb") as stream:
            self.assertEqual([(p.mediabox.width, p.mediabox.height) for p in PdfReader(stream).pages],
                             [(160, 240), (200, 120)])
        saved = output.read_bytes()
        with self.assertRaises(ValueError):
            photos_to_pdf(items[::-1], output)
        self.assertEqual(output.read_bytes(), saved)

    def test_resize_preserves_proportions_and_refuses_changed_source(self):
        source = self.make_image("first.png", (200, 120))
        item = inspect_image(source)
        original = source.read_bytes()
        output = self.root / "resized.jpg"
        resize_image(item, output, 100)
        with Image.open(output) as image:
            self.assertEqual(image.size, (100, 60))
            self.assertEqual(image.format, "JPEG")
        self.assertEqual(source.read_bytes(), original)
        source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            resize_image(item, self.root / "later.png", 100)
