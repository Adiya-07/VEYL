"""Conservative physical window-area selection and capture revalidation."""
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from veyl import screen_context as screen
from veyl.path_policy import PathDenied
from veyl.window_control import Target
from veyl.window_ocr import WindowOcrBackend, resolve_window_area


class FakeBackend:
    def __init__(self):
        self.target = Target(123, 55, 7, "Report - Notepad")
        self.rows = [self.target]
        self.size = (640, 480)
        self.boxes = {123: (100, 50, 400, 350)}
        self.hidden = set()
        self.higher = []

    def snapshot(self):
        return list(self.rows)

    def visible(self, handle):
        return handle not in self.hidden

    def bounds(self, handle):
        return self.boxes[handle]

    def primary_size(self):
        return self.size

    def higher_windows(self, handle):
        return iter(self.higher)


class WindowAreaTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()

    def test_unique_window_rectangle(self):
        area = resolve_window_area("notepad", self.backend, require_uncovered=True)
        self.assertEqual(area.bounds, (100, 50, 400, 350))
        self.assertEqual(area.primary_size, (640, 480))
        self.assertEqual(area.label, "Report - Notepad")

    def test_duplicate_missing_and_invisible_window_rejected(self):
        with self.assertRaisesRegex(PathDenied, "unique"):
            resolve_window_area("other", self.backend)
        self.backend.rows.append(Target(124, 56, 8, "Other - Notepad"))
        with self.assertRaisesRegex(PathDenied, "unique"):
            resolve_window_area("notepad", self.backend)
        self.backend.rows.pop()
        self.backend.hidden.add(123)
        with self.assertRaisesRegex(PathDenied, "minimized"):
            resolve_window_area("notepad", self.backend)

    def test_off_primary_or_invalid_bounds(self):
        for box in ((-1, 50, 400, 350), (100, 50, 641, 350), (100, 50, 100, 350)):
            with self.subTest(box=box), self.assertRaisesRegex(PathDenied, "primary display"):
                self.backend.boxes[123] = box
                resolve_window_area("notepad", self.backend)

    def test_overlap_and_unrelated_titleless_overlay(self):
        self.backend.higher = [456]
        self.backend.boxes[456] = (50, 50, 101, 100)
        with self.assertRaisesRegex(PathDenied, "overlaps"):
            resolve_window_area("notepad", self.backend, require_uncovered=True)
        self.backend.hidden.add(456)
        resolve_window_area("notepad", self.backend, require_uncovered=True)
        self.backend.hidden.clear()
        self.backend.boxes[456] = (0, 0, 100, 50)
        resolve_window_area("notepad", self.backend, require_uncovered=True)

    @unittest.skipUnless(sys.platform == "win32", "Native Windows binding smoke check")
    def test_native_api_binding_without_capture(self):
        backend = WindowOcrBackend()
        self.assertIsNotNone(backend.dwm)
        self.assertIsNotNone(backend.monitor_info)


class WindowScreenTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.setup = screen.OcrSetup(Mock(), (), "eng")
        self.enterContext(patch.object(screen, "_ocr_setup", return_value=self.setup))
        self.enterContext(patch.object(screen, "WindowOcrBackend", return_value=self.backend))
        self.capture = self.enterContext(patch.object(screen, "_capture_primary", side_effect=self.fixture))
        self.recognize = self.enterContext(patch.object(screen, "_recognize", return_value="Visible document"))
        self.approve = Mock(return_value="y")

    def fixture(self):
        image = Image.new("RGB", self.backend.size, "black")
        draw = ImageDraw.Draw(image)
        draw.rectangle((100, 50, 399, 349), fill="white")
        draw.text((120, 60), "Report", fill="gray")
        return image

    def test_named_window_crops_and_confirms_one_capture(self):
        from io import BytesIO
        reply = screen.run_screen_command('read window "Notepad"', request_user=self.approve)
        self.assertIn("Report - Notepad", reply)
        self.assertIn("Visible document", reply)
        self.assertIn("not hidden app content", reply)
        self.assertIn("PID 55", self.approve.call_args.args[0].plan)
        with Image.open(BytesIO(self.recognize.call_args.args[0])) as encoded:
            self.assertEqual(encoded.size, (300, 300))
            self.assertGreater(encoded.getextrema()[0], 0)
        self.capture.assert_called_once()
        self.approve.assert_called_once()

    def test_approval_declined_no_capture(self):
        self.approve.return_value = "n"
        self.assertIn("cancelled", screen.read_screen(window="Notepad", request_user=self.approve))
        self.capture.assert_not_called()
        self.recognize.assert_not_called()

    def test_geometry_or_identity_changed_at_approval(self):
        def moved(_):
            self.backend.boxes[123] = (101, 50, 400, 350)
            return "y"
        self.assertIn("changed after approval", screen.read_screen(window="Notepad", request_user=moved))
        self.capture.assert_not_called()
        self.recognize.assert_not_called()
        self.backend.boxes[123] = (100, 50, 400, 350)
        def replaced(_):
            self.backend.rows = [Target(123, 56, 7, "Report - Notepad")]
            return "y"
        self.assertIn("changed after approval", screen.read_screen(window="Notepad", request_user=replaced))
        self.capture.assert_not_called()

    def test_cover_appears_after_capture_and_discards_pixels(self):
        image = self.fixture()
        def capture():
            self.backend.higher = [456]
            self.backend.boxes[456] = (100, 50, 200, 200)
            return image
        self.capture.side_effect = capture
        self.assertIn("overlaps", screen.read_screen(window="Notepad", request_user=self.approve))
        self.recognize.assert_not_called()
        with self.assertRaises(ValueError):
            image.getpixel((0, 0))

    def test_capture_geometry_mismatch(self):
        self.capture.side_effect = lambda: Image.new("RGB", (320, 240), "white")
        self.assertIn("coordinates disagree", screen.read_screen(window="Notepad", request_user=self.approve))
        self.recognize.assert_not_called()

    def test_window_location_offset(self):
        self.recognize.return_value = screen.TSV_HEADER + "\n5\t1\t1\t1\t1\t1\t10\t20\t30\t15\t99\tSave\n"
        reply = screen.run_screen_command("find Save in Notepad window", request_user=self.approve)
        self.assertIn("x=110, y=70, width=30, height=15", reply)
        self.assertIn("Found 1", reply)
        self.assertTrue(self.recognize.call_args.kwargs["structured"])
