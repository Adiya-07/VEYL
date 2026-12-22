"""Specialized handlers must reject changed output folders like the executor."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfWriter

from veyl.archives import create_zip, extract_zip
from veyl.conversion import convert_file
from veyl.image_commands import run_image_command
from veyl.media_commands import run_media_command
from veyl.path_policy import AccessPolicy, PathDenied
from veyl.pdf_merge import inspect_input, merge_copy


class SpecializedApprovalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.output = self.root / "output"
        self.output.mkdir()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        mock = patch.object(AccessPolicy, "load", return_value=self.policy)
        mock.start()
        self.addCleanup(mock.stop)
        self.photo = self.root / "photo.png"
        with Image.new("RGB", (24, 24), "white") as image:
            image.save(self.photo)

    def swap(self):
        self.output.rename(self.root / "previous-output")
        self.output.mkdir()

    def approve(self, _):
        self.swap()
        return "y"

    def test_convert_refuses_replaced_output_folder(self):
        target = self.output / "photo.jpg"
        with self.assertRaises(PathDenied):
            convert_file(self.photo, target, request_user=self.approve)
        self.assertFalse(target.exists())

    def test_image_command_refuses_replaced_output_folder(self):
        target = self.output / "resized.png"
        result = run_image_command(f'resize photo.png to 12 pixels save as "{target}"',
                                   workspace=self.root, policy=self.policy, request_user=self.approve)
        self.assertIn("refused", result)
        self.assertFalse(target.exists())

    def test_zip_create_refuses_replaced_output_folder(self):
        target = self.output / "photos.zip"
        with self.assertRaises(PathDenied):
            create_zip([self.photo], target, request_user=self.approve)
        self.assertFalse(target.exists())

    def test_zip_extract_refuses_replaced_output_folder(self):
        source = self.root / "a.zip"
        with zipfile.ZipFile(source, "w") as z:
            z.writestr("a.txt", "contents")
        target = self.output / "files"
        with self.assertRaises(PathDenied):
            extract_zip(source, target, request_user=self.approve)
        self.assertFalse(target.exists())

    def test_merge_refuses_replaced_output_folder(self):
        items = []
        for name in ("a.pdf", "b.pdf"):
            source = self.root / name
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.write(source)
            items.append(inspect_input(source))
        target = self.output / "merged.pdf"
        def approve(*_):
            self.swap()
            return True
        with self.assertRaises(PathDenied):
            merge_copy(items, target, approve)
        self.assertFalse(target.exists())

    def test_media_does_not_dispatch_after_folder_change(self):
        source = self.root / "clip.mp4"
        source.write_bytes(b"dummy input")
        target = self.output / "clip_trim.mp4"
        with patch("veyl.media_commands.transform_media", return_value=str(target)) as transform:
            result = run_media_command(f'trim clip.mp4 from 0 to 1 seconds save as "{target}"',
                                       workspace=self.root, policy=self.policy, request_user=self.approve)
        transform.assert_not_called()
        self.assertIn("refused", result)

    def test_advanced_pdf_refuses_replaced_output_folder(self):
        from veyl.pdf_advanced import run_advanced_pdf
        source = self.root / "report.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_blank_page(width=100, height=100)
        writer.write(source)
        target = self.output / "edited.pdf"
        result = run_advanced_pdf('remove pages 1 from report.pdf', None, self.policy, self.root,
                                  lambda *_: target, request_user=self.approve)
        self.assertIn("refused", result)
        self.assertFalse(target.exists())

    def test_shared_transform_refuses_destination_folder_changed_in_validation(self):
        from veyl.editing import transform_file
        source = self.root / "input.txt"
        source.write_text("input")
        target = self.output / "edited.txt"
        def transform(snapshot, output):
            output.write_text(snapshot.read_text())
        def validate(_):
            self.swap()
            return True
        with self.assertRaises(PathDenied):
            transform_file(source, target, transform, validate)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_text(), "input")
