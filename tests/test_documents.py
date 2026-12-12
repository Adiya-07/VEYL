import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from openpyxl import Workbook, load_workbook
from pypdf import PdfWriter

from veyl.conversion import convert_file
from veyl.conversion_commands import run_conversion_command
from veyl.path_policy import AccessPolicy
from veyl.session import SessionContext


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.policy = AccessPolicy({str(self.root): "read_write"})
        p = patch.object(AccessPolicy, "load", return_value=self.policy)
        p.start()
        self.addCleanup(p.stop)
        self.kw = {"request_user": lambda _: "y"}

    def test_csv_excel_roundtrip(self):
        source = self.root / "data.csv"
        rows = [["Name", "ID"], ["Ada", "0012"], ["a,b", "hello"]]
        with source.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
        original = source.read_bytes()
        target = self.root / "data.xlsx"
        convert_file(source, target, **self.kw)
        book = load_workbook(target)
        try:
            self.assertEqual(book.active["B2"].value, "0012")
        finally:
            book.close()
        back = self.root / "back.csv"
        convert_file(target, back, **self.kw)
        with back.open(encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), rows)
        self.assertEqual(source.read_bytes(), original)

    def test_word_context(self):
        source = self.root / "note.txt"
        source.write_text("Hello\nWorld", encoding="utf-8")
        context = SessionContext()
        context.remember(source)
        kw = dict(self.kw, context=context, policy=self.policy, workspace=self.root)
        self.assertIn("Saved:", run_conversion_command("bro turn that document into docx real quick", **kw))
        self.assertEqual([p.text for p in Document(context.path).paragraphs], ["Hello", "World"])
        self.assertIn("Saved:", run_conversion_command("convert it to txt save as exported.txt", **kw))
        self.assertEqual((self.root / "exported.txt").read_text(encoding="utf-8"), "Hello\nWorld")

    def test_formula_and_multi_sheet_refusal(self):
        source = self.root / "data.xlsx"
        target = self.root / "data.csv"
        book = Workbook()
        book.active["A1"] = "=1+1"
        book.save(source)
        book.close()
        with self.assertRaises(ValueError):
            convert_file(source, target, **self.kw)
        book = Workbook()
        book.create_sheet("Second")
        book.save(source)
        book.close()
        with self.assertRaises(ValueError):
            convert_file(source, target, **self.kw)
        self.assertFalse(target.exists())
        self.assertIsNone(convert_file(source, target, request_user=lambda _: None))

    def test_blank_pdf(self):
        source = self.root / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(source)
        with self.assertRaisesRegex(ValueError, "OCR"):
            convert_file(source, self.root / "blank.txt", **self.kw)
        self.assertFalse((self.root / "blank.txt").exists())
