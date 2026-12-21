"""Metadata and content discovery, privacy boundaries and explicit selections."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from veyl.discovery import SearchQuery, discover, modified_window, minimum_size
from veyl.discovery_commands import parse_discovery, run_discovery_command, render_query
from veyl.path_policy import AccessPolicy, PathDenied, stat_identity
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.understanding import decode


def make_pdf(path, text):
    from pypdf import PdfWriter
    from pypdf.generic import (NameObject, DictionaryObject, DecodedStreamObject)
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        policy = patch.object(AccessPolicy, "load", return_value=self.policy)
        policy.start()
        self.addCleanup(policy.stop)
        self.executor = Mock(return_value={"result": "ok"})
        self.context = SessionContext(self.executor)
        self.planner = Mock()

    def put(self, name, text="sample"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def find(self, **kwargs):
        return discover(SearchQuery(**kwargs), self.policy, self.root)

    def command(self, text):
        return run_discovery_command(text, self.context, policy=self.policy, workspace=self.root)

    def names(self, result):
        return [hit.path.name for hit in result.hits]

    def test_natural_examples_and_canonical_roundtrip(self):
        examples = [
            ("find the presentation I edited yesterday", SearchQuery(kind="presentation", modified="yesterday")),
            ("where's my insurance hackathon PPT?", SearchQuery(kind="PPT", query="insurance hackathon")),
            ("find the PDF that contains my semester marks", SearchQuery(kind="PDF", contains="my semester marks")),
            ("show me large videos", SearchQuery(kind="videos", min_size="large")),
            ("show me videos larger than 100 MB", SearchQuery(kind="videos", min_size="100 MB")),
            ("find files about insurance in backup", SearchQuery(query="insurance", folder="backup")),
        ]
        for text, expected in examples:
            with self.subTest(text=text):
                self.assertEqual(parse_discovery(text), expected)
                self.assertEqual(parse_discovery(render_query(expected)), expected)
        self.assertIsNone(parse_discovery("find report.pdf"))
        self.assertIsNone(parse_discovery("find all .pdf files"))

    def test_rank_filename_and_topic_synonyms(self):
        name = self.put("insurance_hackathon.txt")
        synonym = self.put("insurance_ideathon.txt")
        contents = self.put("notes.txt", "Insurance hackathon proposal")
        self.put("insurance_only.txt")
        results = self.find(query="insurance hackathon")
        self.assertEqual([hit.path for hit in results.hits], [name, synonym, contents])
        self.assertGreater(results.hits[0].score, results.hits[1].score)
        self.assertGreater(results.hits[1].score, results.hits[2].score)

    def test_folder_topics_and_scope(self):
        a = self.put("college/assignment/notes.txt")
        self.put("personal/notes.txt")
        self.assertEqual([h.path for h in self.find(query="university coursework", folder="college").hits], [a])
        self.assertEqual([h.path for h in self.find(query="coursework", folder="college").hits], [a])
        self.assertEqual([h.path for h in self.find(query="university coursework").hits], [a])

    def test_windows_stat_and_fstat_use_the_same_birth_time(self):
        # Windows can report creation time for a path and change time for
        # the same open handle. They must still refer to the same file.
        common = dict(st_mode=stat.S_IFREG | 0o666, st_nlink=1, st_ino=22,
                      st_dev=7, st_size=100, st_mtime_ns=300,
                      st_birthtime_ns=100, st_file_attributes=0)
        path_stat = SimpleNamespace(**common, st_ctime_ns=100)
        handle_stat = SimpleNamespace(**common, st_ctime_ns=200)
        self.assertEqual(stat_identity(path_stat, windows=True),
                         stat_identity(handle_stat, windows=True))
        self.assertNotEqual(stat_identity(path_stat, windows=False),
                            stat_identity(handle_stat, windows=False))
        handle_stat.st_ino = 23
        self.assertNotEqual(stat_identity(path_stat, windows=True),
                            stat_identity(handle_stat, windows=True))
        handle_stat.st_nlink = 2
        with self.assertRaises(PathDenied):
            stat_identity(handle_stat, windows=True)

    def test_actual_text_content_not_filename_only(self):
        good = self.put("notes.txt", "Semester marks: 88 and 91")
        self.put("semester marks.txt", "not the requested content")
        result = self.find(contains="my semester marks", kind="txt")
        self.assertEqual([h.path for h in result.hits], [good])
        self.assertNotIn("88 and 91", result.describe())
        self.assertIn("local document text match", result.describe())

    def test_pdf_content_is_read_in_worker(self):
        good = self.root / "marks.pdf"
        make_pdf(good, "semester marks 91")
        make_pdf(self.root / "other.pdf", "semester timetable")
        (self.root / "broken.pdf").write_bytes(b"not a PDF")
        result = self.find(kind="pdf", contains="semester marks")
        self.assertEqual([h.path for h in result.hits], [good])
        self.assertEqual(result.content_skipped, 1)
        self.assertNotIn("semester marks 91", result.describe())

    def test_docx_and_pptx_text_locally(self):
        from docx import Document
        doc = Document()
        doc.add_paragraph("insurance claims processing")
        doc.save(self.root / "proposal.docx")
        # Minimal Office parts deliberately exercise the XML reader without
        # needing a presentation dependency.
        with ZipFile(self.root / "talk.pptx", "w") as zip_file:
            zip_file.writestr("ppt/slides/slide1.xml",
                              '<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:t>insurance claims processing</a:t></a:p>')
        self.assertEqual(set(self.names(self.find(contains="claims processing"))), {"proposal.docx", "talk.pptx"})
        self.assertEqual(self.names(self.find(kind="presentation", query="insurance claims")), ["talk.pptx"])

    def test_xlsx_text_search(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active["A1"] = "semester marks"
        book.save(self.root / "results.xlsx")
        book.close()
        self.assertEqual(self.names(self.find(kind="spreadsheet", contains="semester marks")), ["results.xlsx"])

    def test_metadata_modified_yesterday_and_type(self):
        now = datetime(2026, 12, 21, 12, 0, 0)
        good = self.put("old.pptx")
        other = self.put("today.pptx")
        self.put("yesterday.txt")
        yesterday = (now - timedelta(days=1)).timestamp()
        os.utime(good, (yesterday, yesterday))
        os.utime(other, (now.timestamp(), now.timestamp()))
        result = discover(SearchQuery(kind="presentation", modified="yesterday"), self.policy, self.root, now=now)
        self.assertEqual(self.names(result), ["old.pptx"])

    def test_size_units_and_filter(self):
        self.assertEqual(minimum_size("large"), 100 * 1024 * 1024)
        self.assertEqual(minimum_size("1 MB"), 1_000_000)
        self.assertEqual(minimum_size("1 MiB"), 1_048_576)
        good = self.root / "large.mp4"
        with good.open("wb") as stream:
            stream.truncate(2_000_000)
        self.put("tiny.mp4")
        self.put("document.txt", "x" * 50)
        self.assertEqual(self.names(self.find(kind="video", min_size="1 MB")), ["large.mp4"])

    def test_blocked_and_read_only_policy(self):
        allowed = self.put("visible/notes.txt", "insurance")
        blocked = self.put("private/notes.txt", "insurance")
        self.policy.rules[str(allowed.parent)] = "read_only"
        self.policy.rules[str(blocked.parent)] = "blocked"
        self.assertEqual([h.path for h in self.find(contains="insurance").hits], [allowed])
        with self.assertRaises(PathDenied):
            self.find(contains="insurance", folder="private")

    def test_reject_traversal_and_links(self):
        with self.assertRaises(PathDenied):
            self.find(query="report", folder="../outside")
        original = self.put("source.txt", "insurance")
        link = self.root / "linked.txt"
        try:
            link.symlink_to(original)
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertEqual(self.names(self.find(contains="insurance")), ["source.txt"])
        try:
            os.link(original, self.root / "hard.txt")
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertEqual(self.names(self.find(contains="insurance")), [])

    def test_untrusted_office_xml_refused(self):
        path = self.root / "malicious.docx"
        with ZipFile(path, "w") as package:
            package.writestr("word/document.xml", '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///secret">]><a>&x;</a>')
        result = self.find(contains="secret")
        self.assertEqual(result.total, 0)
        self.assertEqual(result.content_skipped, 1)

    def test_resource_limits_report_partial(self):
        for i in range(6):
            self.put(f"file{i}.txt", "insurance")
        with patch("veyl.discovery.MAX_ENTRIES", 2):
            result = self.find(kind="txt")
        self.assertTrue(result.limited)
        self.assertLessEqual(result.scanned, 2)
        with patch("veyl.discovery.MAX_DOCUMENTS", 1):
            result = self.find(contains="insurance")
        self.assertTrue(result.limited)
        self.assertEqual(result.total, 1)
        self.assertEqual(result.content_skipped, 5)

    def test_discovery_display_limit_is_not_selection(self):
        for i in range(35):
            self.put(f"insurance{i}.txt")
        # Type only is an explicit discovery command; no implicit selection.
        result = self.find(kind="txt")
        self.assertEqual(result.total, 35)
        self.assertEqual(len(result.hits), 30)
        self.context.remember_discovery(result)
        self.assertFalse(self.context.selection)
        self.assertIn("distinct numbers", self.context.handle("select result 31"))
        self.assertFalse(self.context.selection)

    def test_results_do_not_become_it_automatically(self):
        old = self.put("old.txt")
        self.context.remember(old)
        self.put("new.txt", "insurance")
        self.assertIn("1 matching", self.command("find files about insurance"))
        with self.assertRaises(PathDenied):
            self.context.resolve()
        self.assertIn("explicitly selected", self.context.handle("select result 1"))
        self.assertEqual(self.context.resolve().name, "new.txt")

    def test_select_group_in_displayed_order(self):
        self.put("alpha.txt", "insurance")
        self.put("beta.txt", "insurance")
        self.command("find documents containing insurance")
        paths = tuple(hit.path for hit in self.context.discovery_results[0].hits)
        self.assertIn("2 file(s)", self.context.handle("select results 2, 1"))
        self.assertEqual(self.context.resolve_many(), paths[::-1])

    def test_stale_revoked_and_expired_results(self):
        path = self.put("report.txt", "insurance")
        self.command("find documents containing insurance")
        path.write_text("insurance updated")
        self.assertIn("changed", self.context.handle("select result 1"))
        self.command("find documents containing insurance")
        self.policy.rules[str(path)] = "blocked"
        self.assertIn("unavailable", self.context.handle("select result 1"))
        self.policy.rules.pop(str(path))
        self.command("find documents containing insurance")
        with patch("veyl.session.monotonic", return_value=10**12):
            self.assertIn("expired", self.context.handle("select result 1"))

    def test_no_matches_clears_previous_context(self):
        path = self.put("old.txt")
        self.context.remember(path)
        self.assertIn("0 matching", self.command("find documents containing unicorn"))
        with self.assertRaises(PathDenied):
            self.context.resolve()

    def test_unsupported_access_history_not_invented(self):
        self.assertIn("Last-opened history", self.command("show me large videos I haven't opened recently"))

    def test_model_semantic_discovery_review_then_local_search(self):
        self.put("marks.txt", "semester marks")
        self.planner.understand.return_value = json.dumps({
            "intent": "discover_files", "evidence": "look for",
            "slots": {"kind": "documents", "contains": "semester marks"}})
        def route(text):
            reply = self.context.handle(text)
            if reply is not None:
                return reply
            return route_request(text, planner=self.planner, context=self.context,
                                 apps=Mock(), window_session=Mock(), read_command=Mock())
        with patch("veyl.discovery_commands.DEFAULT_WORKSPACE", self.root):
            answer = route("Could you look for documents whose contents mention semester marks?")
            self.assertIn('discover files type "documents" containing "semester marks"', answer)
            self.assertIsNone(self.context.discovery_results)
            answer = route("accept plan")
            self.assertIn("marks.txt", answer)
        self.planner.understand.assert_called_once_with("Could you look for documents whose contents mention semester marks?")
        self.executor.assert_not_called()
        self.assertFalse(self.context.selection)

    def test_model_cannot_invent_search_scope(self):
        text = "find documents about insurance"
        raw = json.dumps({"intent": "discover_files", "evidence": "find",
                          "slots": {"query": "insurance", "kind": "documents", "folder": "private"}})
        with self.assertRaises(ValueError):
            decode(raw, text)


if __name__ == "__main__":
    unittest.main()
