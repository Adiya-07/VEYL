import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from veyl.media import _run, _probe, transform_media
from veyl.path_policy import AccessPolicy
from veyl.session import _selection_identity


class MediaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        p = patch.object(AccessPolicy, "load", return_value=AccessPolicy({str(self.root): "read_write"}))
        p.start()
        self.addCleanup(p.stop)
        self.source = self.root / "clip.mp4"
        result = _run(["-v", "error", "-f", "lavfi", "-i", "testsrc=size=96x64:rate=10",
                       "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                       "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                       "-c:a", "aac", "-threads", "2", str(self.source)])
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.identity = _selection_identity(self.source)
        self.original = self.source.read_bytes()

    def test_conversion_audio_and_trim(self):
        for dst in ("mkv", "mp3", "wav"):
            with self.subTest(format=dst):
                output = self.root / ("result." + dst)
                transform_media(self.source, output, ("mp4", dst), self.identity)
                self.assertAlmostEqual(_probe(output, dst)[0], 2, delta=.35)
        output = self.root / "trim.mp4"
        transform_media(self.source, output, ("mp4", "mp4"), self.identity, start=0, end=1)
        self.assertAlmostEqual(_probe(output, "mp4")[0], 1, delta=.35)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_refusal(self):
        target = self.root / "bad.mp4"
        with self.assertRaises(ValueError):
            transform_media(self.source, target, ("mp4", "mp4"), self.identity, start=0, end=20)
        self.assertFalse(target.exists())
        with self.assertRaises(ValueError):
            transform_media(self.source, self.source, ("mp4", "mp4"), self.identity)
        self.assertEqual(self.source.read_bytes(), self.original)
