import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from veyl.archives import create_zip, extract_zip, inspect_zip
from veyl.path_policy import AccessPolicy


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        mock = patch.object(AccessPolicy, "load", return_value=AccessPolicy({str(self.root): "read_write"}))
        mock.start()
        self.addCleanup(mock.stop)
        self.yes = lambda _: "y"

    def test_folder_roundtrip(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "nested").mkdir()
        (folder / "nested" / "note.txt").write_text("hello", encoding="utf-8")
        target = self.root / "data.zip"
        create_zip([folder], target, request_user=self.yes)
        self.assertIn(("folder/nested/note.txt", 5), inspect_zip(target))
        out = self.root / "extracted"
        extract_zip(target, out, request_user=self.yes)
        self.assertEqual((out / "folder" / "nested" / "note.txt").read_text(encoding="utf-8"), "hello")
        self.assertTrue((folder / "nested" / "note.txt").is_file())
        with self.assertRaises(ValueError):
            extract_zip(target, out, request_user=self.yes)

    def test_bad_members(self):
        for i, name in enumerate(("../escape.txt", "/absolute.txt", "C:/escape.txt",
                                  "folder/../escape", "folder\\escape", "CON.txt")):
            source = self.root / ("bad" + str(i) + ".zip")
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(name.replace("\\", "/"), "bad")
            if "\\" in name:
                # ZipInfo normalizes Windows separators when writing. Patch both
                # ZIP headers to test the actual unnormalized archive member.
                source.write_bytes(source.read_bytes().replace(
                    name.replace("\\", "/").encode(), name.encode()))
            target = self.root / ("out" + str(i))
            with self.subTest(member=name), self.assertRaises(ValueError):
                extract_zip(source, target, request_user=self.yes)
            self.assertFalse(target.exists())

    def test_cancel_and_collision(self):
        source = self.root / "a.txt"
        source.write_text("hi", encoding="utf-8")
        target = self.root / "a.zip"
        self.assertIsNone(create_zip([source], target, request_user=lambda _: None))
        self.assertFalse(target.exists())
        create_zip([source], target, request_user=self.yes)
        out = self.root / "out"
        def collision(_):
            out.mkdir()
            return "y"
        with self.assertRaises(ValueError):
            extract_zip(target, out, request_user=collision)
        self.assertEqual(list(out.iterdir()), [])

    def test_contextual_archive_commands(self):
        from veyl.archive_commands import run_archive_command
        from veyl.session import SessionContext
        folder = self.root / "notes"
        folder.mkdir()
        note = folder / "a.txt"
        note.write_text("hi", encoding="utf-8")
        context = SessionContext()
        kw = dict(context=context, workspace=self.root, request_user=self.yes)
        self.assertIn("Saved:", run_archive_command("yo zip notes real quick", **kw))
        self.assertEqual(context.path, self.root / "notes.zip")
        self.assertIn("a.txt", run_archive_command("show me what's inside that archive", **kw))
        self.assertIn("Saved:", run_archive_command("extract it", **kw))
        self.assertTrue((self.root / "notes_extracted" / "notes" / "a.txt").is_file())
        context.clear()
        context._remember_search([str(note)])
        self.assertIn("Saved:", run_archive_command("compress those files into backup.zip", **kw))
        self.assertEqual(context.path, self.root / "backup.zip")
        self.assertIsNone(run_archive_command("compress a.pdf", **kw))
        self.assertIsNone(run_archive_command("extract pages 1 to 2 from a.pdf", **kw))
