import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from PIL import Image
from veyl.conversion_commands import run_conversion_command
from veyl.image_commands import run_image_command
from veyl.path_policy import AccessPolicy
from veyl.session import SessionContext


class ImageCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        policy = AccessPolicy({str(self.root): "read_write"})
        mock = patch.object(AccessPolicy, "load", return_value=policy)
        mock.start()
        self.addCleanup(mock.stop)
        self.source = self.root / "photo.png"
        with Image.new("RGB", (80, 40), "red") as image:
            image.save(self.source)
        self.context = SessionContext()
        self.context.remember(self.source)
        self.kw = dict(context=self.context, policy=policy, workspace=self.root,
                       request_user=lambda _: "y")

    def test_flexible_conversion_and_context(self):
        classifier = Mock(side_effect=AssertionError("Fast path should not call AI"))
        result = run_conversion_command("bro turn that photo into a jpg real quick", classify=classifier, **self.kw)
        self.assertIn("Saved:", result)
        self.assertEqual(self.context.path, self.root / "photo.jpg")
        classifier.assert_not_called()

    def test_model_fallback_literal_guard(self):
        classifier = Mock(return_value='{"intent":"convert","source":"photo.png","format":"webp"}')
        self.assertIn("Saved:", run_conversion_command("i need photo.png as webp right now", classify=classifier, **self.kw))
        classifier.assert_called_once()
        classifier.return_value = '{"intent":"convert","source":"invented.png","format":"bmp"}'
        self.assertIn("refused", run_conversion_command("i need photo.png as bmp right now", classify=classifier, **self.kw))
        self.assertFalse((self.root / "photo.bmp").exists())
        self.assertIsNone(run_conversion_command("do not turn photo.png into tiff", classify=classifier, **self.kw))
        self.assertFalse((self.root / "photo.tiff").exists())

    def test_contextual_image_edits(self):
        self.assertIn("Saved:", run_image_command("yo turn that image left real quick", **self.kw))
        with Image.open(self.context.path) as image:
            self.assertEqual(image.size, (40, 80))
        self.assertIn("Saved:", run_image_command("could you flip it horizontally?", **self.kw))
        self.assertIn("Saved:", run_image_command("resize it to 20 pixels wide", **self.kw))
        with Image.open(self.context.path) as image:
            self.assertEqual(image.size, (20, 40))
        self.assertIn("Saved:", run_image_command("crop it to 0,0,10,20", **self.kw))
        self.assertTrue(self.source.is_file())

    def test_compression_and_cancellation(self):
        source = self.root / "large.jpg"
        with Image.effect_noise((200, 200), 80).convert("RGB") as image:
            image.save(source, quality=100)
        self.assertIn("Saved:", run_image_command("compress large.jpg to quality 30", **self.kw))
        self.assertLess((self.root / "large_compress.jpg").stat().st_size, source.stat().st_size)
        kw = dict(self.kw, request_user=lambda _: None)
        self.assertIn("cancelled", run_image_command("rotate photo.png by 90 degrees", **kw))
        self.assertFalse((self.root / "photo_rotate.png").exists())
        self.assertIsNone(run_image_command("compress report.pdf", **self.kw))
