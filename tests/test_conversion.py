import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader
from veyl.conversion import convert_file, supported_targets
from veyl.conversion_commands import run_conversion_command
from veyl.images import edit_image, inspect_image
from veyl.path_policy import AccessPolicy


class ConversionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.policy = AccessPolicy({str(self.root): "read_write"})
        mock = patch.object(AccessPolicy, "load", return_value=self.policy)
        mock.start()
        self.addCleanup(mock.stop)
        self.source = self.root / "photo.png"
        with Image.new("RGBA", (60, 40), (255, 0, 0, 0)) as image:
            image.save(self.source)
        self.original = self.source.read_bytes()

    def test_conversions_and_dimensions(self):
        for extension, fmt in [("jpg", "JPEG"), ("webp", "WEBP"), ("bmp", "BMP"), ("tiff", "TIFF")]:
            with self.subTest(extension=extension):
                target = self.root / ("output." + extension)
                convert_file(self.source, target, request_user=lambda _: "y")
                with Image.open(target) as image:
                    self.assertEqual(image.format, fmt)
                    self.assertEqual(image.size, (60, 40))
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_pdf_and_command(self):
        result = run_conversion_command("yo convert photo.png to pdf", policy=self.policy,
                                        workspace=self.root, request_user=lambda _: "y")
        self.assertIn("Saved:", result)
        with (self.root / "photo.pdf").open("rb") as stream:
            self.assertEqual(len(PdfReader(stream).pages), 1)
        self.assertIn("webp", supported_targets(self.source))

    def test_refusal_cancel_and_stale(self):
        target = self.root / "photo.jpg"
        self.assertIsNone(convert_file(self.source, target, request_user=lambda _: None))
        self.assertFalse(target.exists())
        with self.assertRaises(ValueError):
            convert_file(self.source, self.root / "out.mp4", request_user=lambda _: "y")
        target.write_bytes(b"existing")
        with self.assertRaises(ValueError):
            convert_file(self.source, target, request_user=lambda _: "y")
        self.assertEqual(target.read_bytes(), b"existing")
        target.unlink()
        def changed(_):
            self.source.write_bytes(b"changed")
            return "y"
        with self.assertRaises(ValueError):
            convert_file(self.source, target, request_user=changed)
        self.assertFalse(target.exists())

    def test_crop_rotation_flip(self):
        item = inspect_image(self.source)
        for operation, box, size in [("crop", (5, 5, 20, 25), (15, 20)),
                                     ("rotate90", None, (40, 60)),
                                     ("flip_horizontal", None, (60, 40))]:
            output = self.root / (operation + ".png")
            edit_image(item, output, operation, box=box)
            with Image.open(output) as image:
                self.assertEqual(image.size, size)
        with self.assertRaises(ValueError):
            edit_image(item, self.root / "bad.png", "crop", box=(0, 0, 100, 100))
        self.assertEqual(self.source.read_bytes(), self.original)
