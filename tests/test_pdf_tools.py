"""PDF integration tests with generated, distinct-size blank pages."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from pypdf import PdfReader, PdfWriter
from veyl.executor import execute_tool_call
from veyl.path_policy import AccessPolicy
from veyl.pdf_commands import run_pdf_command
from veyl.session import SessionContext


class PdfTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "report.pdf"
        self.make_pdf()
        self.original = self.source.read_bytes()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.confirm = Mock(return_value=True)
        for mock in (patch("veyl.executor.AccessPolicy.load", return_value=self.policy),
                     patch("veyl.executor.confirm", self.confirm),
                     patch("veyl.executor._log")):
            mock.start()
            self.addCleanup(mock.stop)
        self.context = SessionContext()

    def make_pdf(self, widths=(100, 200, 300, 400), password=None):
        writer = PdfWriter()
        for width in widths:
            writer.add_blank_page(width=width, height=500)
        if password:
            writer.encrypt(password)
        with self.source.open("wb") as stream:
            writer.write(stream)

    def command(self, text):
        return run_pdf_command(text, self.context.execute, self.context, self.policy, self.root)

    def pages(self, name):
        with (self.root / name).open("rb") as stream:
            return [(int(p.mediabox.width), int(p.rotation)) for p in PdfReader(stream).pages]

    def test_count(self):
        self.assertEqual(self.command("yo how many pages are in report.pdf"), "4 page(s).")

    def test_rotate(self):
        self.assertIn("Saved:", self.command("rotate page 2 of report.pdf by 90 degrees"))
        self.assertEqual(self.pages("report_rotated.pdf"), [(100, 0), (200, 90), (300, 0), (400, 0)])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_remove(self):
        self.assertIn("Saved:", self.command("remove page 3 from report.pdf"))
        self.assertEqual(self.pages("report_removed.pdf"), [(100, 0), (200, 0), (400, 0)])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_extract(self):
        self.assertIn("Saved:", self.command("extract pages 2 to 3 from report.pdf save as extract.pdf"))
        self.assertEqual(self.pages("extract.pdf"), [(200, 0), (300, 0)])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_followup(self):
        self.command("remove page 3 from report.pdf")
        self.assertEqual(self.context.resolve(), self.root / "report_removed.pdf")
        self.assertEqual(self.command("how many pages are in it?"), "3 page(s).")

    def test_decline(self):
        self.confirm.return_value = False
        self.assertIn("declined", self.command("remove page 2 from report.pdf"))
        self.assertFalse((self.root / "report_removed.pdf").exists())

    def test_invalid_page(self):
        for page in (0, 5):
            self.assertNotIn("Saved:", self.command(f"remove page {page} from report.pdf"))
        self.assertFalse((self.root / "report_removed.pdf").exists())

    def test_invalid_angle(self):
        self.assertIn("Invalid arguments", self.command("rotate page 1 of report.pdf by 45 degrees"))
        self.confirm.assert_not_called()

    def test_invalid_range(self):
        self.assertNotIn("Saved:", self.command("extract pages 4 to 2 from report.pdf"))
        self.assertFalse((self.root / "report_extracted.pdf").exists())

    def test_existing_output(self):
        output = self.root / "report_removed.pdf"
        output.write_bytes(b"existing")
        self.assertIn("already exists", self.command("remove page 1 from report.pdf"))
        self.assertEqual(output.read_bytes(), b"existing")

    def test_same_output(self):
        self.assertNotIn("Saved:", self.command("remove page 1 from report.pdf save as report.pdf"))
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_read_only_source(self):
        self.policy.rules[str(self.source)] = "read_only"
        self.assertIn("Saved:", self.command("remove page 1 from report.pdf"))

    def test_blocked_source(self):
        self.policy.rules[str(self.source)] = "blocked"
        self.assertNotIn("Saved:", self.command("remove page 1 from report.pdf"))
        self.confirm.assert_not_called()

    def test_blocked_output(self):
        self.policy.rules[str(self.root / "report_removed.pdf")] = "blocked"
        self.assertNotIn("Saved:", self.command("remove page 1 from report.pdf"))
        self.confirm.assert_not_called()

    def test_wrong_integer_type(self):
        for page in (True, "1", 1.0):
            result = execute_tool_call("pdf_remove", {"source": str(self.source),
                "destination": str(self.root / "out.pdf"), "page": page})
            self.assertIn("Invalid arguments", result["error"])

    def test_wrong_extension(self):
        self.assertNotIn("Saved:", self.command("remove page 1 from report.pdf save as out.txt"))
        self.confirm.assert_not_called()

    def test_corrupt_pdf(self):
        self.source.write_bytes(b"not a pdf")
        self.assertNotIn("Saved:", self.command("remove page 1 from report.pdf"))
        self.assertFalse((self.root / "report_removed.pdf").exists())

    def test_encrypted(self):
        self.make_pdf(password="secret")
        self.assertIn("Encrypted", self.command("remove page 1 from report.pdf"))

    def test_only_page(self):
        self.make_pdf(widths=(100,))
        self.assertIn("only page", self.command("remove page 1 from report.pdf"))

    def test_unsupported_edit(self):
        self.assertIn("Unsupported PDF request", self.command("delete pages 1 and 3 from report.pdf"))
        self.assertIsNone(self.command("delete report.pdf"))
        self.confirm.assert_not_called()

    def test_quoted_filename(self):
        (self.root / "my report.pdf").write_bytes(self.original)
        self.assertEqual(self.command('how many pages are in "my report.pdf"?'), "4 page(s).")

    def test_create_find_and_insert(self):
        self.assertIn("Saved:", self.command("create a PDF called blank.pdf with 4 blank pages"))
        self.assertEqual(len(self.pages("blank.pdf")), 4)
        (self.root / "college").mkdir()
        self.source.rename(self.root / "college" / "report.pdf")
        self.assertIn("college", self.command("find report.pdf"))
        self.assertEqual(self.command("how many pages?"), "4 page(s).")
        self.assertIn("Saved:", self.command("insert 2 blank pages after page 3"))
        self.assertEqual(self.pages("college/report_inserted.pdf"), [(w, 0) for w in (100,200,300,300,300,400)])
        self.assertIn("Saved:", self.command("add a blank page to the beginning"))
        self.assertIn("Saved:", self.command("add 4 blank pages to blank.pdf"))
        self.assertEqual(len(self.pages("blank_inserted.pdf")), 8)

    def test_duplicate_selection_and_stale_reference(self):
        folder = self.root / "college"
        folder.mkdir()
        duplicate = folder / "report.pdf"
        duplicate.write_bytes(self.original)
        self.assertIn("Which file", self.command("remove page 2 from report.pdf"))
        self.confirm.assert_not_called()
        duplicate.write_bytes(b"changed")
        self.assertIn("changed", self.command("1"))
        self.confirm.assert_not_called()
        self.command("remove page 2 from report.pdf")
        self.confirm.return_value = False
        self.assertIn("declined", self.command("2"))

    def test_semantic_pdf(self):
        self.context.remember(self.source)
        reply = run_pdf_command("turn the second page sideways clockwise", self.context.execute,
                                self.context, self.policy, self.root,
                                lambda _: '{"intent":"pdf_rotate","page":2,"angle":90,"target":"it"}')
        self.assertIn("Saved:", reply)

    def test_search_bound_and_suggestions(self):
        from veyl.resolver import discover
        with self.assertRaisesRegex(ValueError, "limit"):
            discover("report.pdf", self.policy, self.root, limit=0)
        self.assertIn("report.pdf", self.command("find reporr.pdf"))

    def test_classifier_cannot_select_a_filename_suffix(self):
        reply = run_pdf_command("turn page two of annual-report.pdf clockwise",
                                self.context.execute, self.context, self.policy, self.root,
                                lambda _: '{"intent":"pdf_rotate","page":2,"angle":90,"target":"report.pdf"}')
        self.assertIn("clarify", reply)
        self.confirm.assert_not_called()

    def test_ordered_selection_rechecks_every_input_and_output(self):
        from veyl.pdf_assembly import selection_state, recheck_selection
        second = self.root / "second.pdf"
        second.write_bytes(self.original)
        output = self.root / "merged.pdf"
        state = selection_state([second, self.source], [output])
        self.assertEqual([path for path, _ in state[0]], [second, self.source])
        recheck_selection(state)
        with patch.object(AccessPolicy, "load", return_value=AccessPolicy({})):
            with self.assertRaises(ValueError):
                recheck_selection(state)
        output.write_bytes(b"occupied")
        with self.assertRaises(ValueError):
            recheck_selection(state)
        output.unlink()
        self.source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            recheck_selection(state)

    def test_window_merge_saves_confirmed_order_and_rechecks(self):
        from veyl.merge_window import inspect_input, merge_copy
        first = self.root / "cover.pdf"
        first.write_bytes(self.original)
        self.make_pdf(widths=(800,))
        items = [inspect_input(p) for p in (first, self.source)]
        dest = self.root / "merged.pdf"
        self.assertIsNone(merge_copy(items, dest, lambda *_: False))
        self.assertFalse(dest.exists())
        def approve(inputs, target):
            self.assertEqual([p for p, _ in inputs], [first, self.source])
            self.assertEqual(target, dest)
            return True
        self.assertEqual(merge_copy(items, dest, approve), dest)
        self.assertEqual(self.pages(dest.name), [(n, 0) for n in (100, 200, 300, 400, 800)])
        with self.assertRaises(ValueError):
            merge_copy(items, dest, approve)
        dest.unlink()
        def change(*_):
            first.write_bytes(b"changed")
            return True
        with self.assertRaises(ValueError):
            merge_copy(items, dest, change)
        self.assertFalse(dest.exists())

    @unittest.skipUnless(os.name == "nt", "Windows directory publication")
    def test_split_window_publishes_both_parts_or_neither(self):
        from veyl.split_window import inspect_input, split_copy
        item = inspect_input(self.source)
        dest = self.root / "Report - Split"
        self.assertIsNone(split_copy(item, 2, dest, lambda _: False))
        self.assertFalse(dest.exists())

        def fail_second(snapshot, first, second, after):
            first.write_bytes(b"first part staged")
            raise OSError("second part failed")

        with patch("veyl.split_window.stage_split", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "second part"):
                split_copy(item, 2, dest, lambda _: True)
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.root.glob(".veyl-split-*")), [])

        self.assertEqual(split_copy(item, 2, dest, lambda _: True), dest)
        self.assertEqual(self.pages("Report - Split/Part 1.pdf"), [(100, 0), (200, 0)])
        self.assertEqual(self.pages("Report - Split/Part 2.pdf"), [(300, 0), (400, 0)])
        with self.assertRaises(ValueError):
            split_copy(item, 1, dest, lambda _: True)
        self.assertEqual(self.source.read_bytes(), self.original)

        def change_input(_):
            self.source.write_bytes(b"changed")
            return True

        other = self.root / "Another split"
        with self.assertRaisesRegex(ValueError, "changed"):
            split_copy(item, 2, other, change_input)
        self.assertFalse(other.exists())

    def test_replace_merge_only_changes_selected_original(self):
        from veyl.merge_window import inspect_input, merge_copy
        other = self.root / "other.pdf"
        other.write_bytes(self.original)
        self.make_pdf(widths=(800,))
        items = [inspect_input(self.source), inspect_input(other)]
        self.assertIsNone(merge_copy(items, self.source, lambda *_: False, replace=True))
        self.assertEqual(self.pages(self.source.name), [(800, 0)])
        merge_copy(items, self.source, lambda *_: True, replace=True)
        self.assertEqual(self.pages(self.source.name), [(n, 0) for n in (800, 100, 200, 300, 400)])
        self.assertEqual(other.read_bytes(), self.original)

    @unittest.skipUnless(os.name == "nt", "Windows directory publication")
    def test_replace_split_removes_original_only_after_publishing_both(self):
        from veyl.split_window import OriginalKept, inspect_input, split_copy
        item = inspect_input(self.source)
        dest = self.root / "Split"
        with patch("veyl.split_window.os.rename", side_effect=OSError("destination locked")):
            with self.assertRaises(OSError):
                split_copy(item, 2, dest, lambda _: True, replace=True)
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(dest.exists())
        with patch.object(Path, "unlink", side_effect=OSError("source locked")):
            with self.assertRaises(OriginalKept):
                split_copy(item, 2, dest, lambda _: True, replace=True)
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertTrue((dest / "Part 2.pdf").is_file())
        split_copy(item, 2, self.root / "Second split", lambda _: True, replace=True)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.pages("Second split/Part 2.pdf"), [(300, 0), (400, 0)])

    def test_edit_replacement_requires_typed_confirmation(self):
        def edit():
            return run_pdf_command("remove page 2 from report.pdf", self.context.execute,
                                   self.context, self.policy, self.root,
                                   choose_save=lambda _: "replace")
        with patch("builtins.input", return_value="y"):
            self.assertIn("cancelled", edit())
        self.assertEqual(self.source.read_bytes(), self.original)
        with patch("builtins.input", return_value="replace_pdf"):
            self.assertIn("Replaced:", edit())
        self.assertEqual(self.pages("report.pdf"), [(100, 0), (300, 0), (400, 0)])
        self.assertFalse((self.root / "report_removed.pdf").exists())

    def test_rearrange_copy_and_replace_require_the_selected_pdf(self):
        from veyl.merge_window import inspect_input
        from veyl.page_editor import save_page_order
        selected = inspect_input(self.source)
        dest = self.root / "reordered.pdf"
        with self.assertRaisesRegex(ValueError, "exactly once"):
            save_page_order(selected, dest, [1, 1, 3, 4])
        self.assertFalse(dest.exists())
        order = [3, 1, 4, 2]
        save_page_order(selected, dest, order)
        self.assertEqual(self.pages(dest.name), [(300, 0), (100, 0), (400, 0), (200, 0)])
        self.assertEqual(self.source.read_bytes(), self.original)
        save_page_order(selected, self.source, order, replace=True)
        self.assertEqual(self.pages(self.source.name), self.pages(dest.name))
        with self.assertRaisesRegex(ValueError, "changed"):
            save_page_order(selected, self.root / "another.pdf", order)

    def test_added_text_is_written_to_the_chosen_page(self):
        from veyl.merge_window import inspect_input
        from veyl.page_editor import save_added_text
        selected = inspect_input(self.source)
        dest = self.root / "text.pdf"
        with self.assertRaisesRegex(ValueError, "fits"):
            save_added_text(selected, dest, {2: [(0.99, 0.2, "Clipped")]})
        self.assertFalse(dest.exists())
        save_added_text(selected, dest, {3: [(0.15, 0.2, "Date (café)")]})
        with dest.open("rb") as stream:
            pages = PdfReader(stream).pages
            self.assertEqual(len(pages), 4)
            self.assertIn("Date (café)", pages[2].extract_text())
            self.assertNotIn("Date", pages[1].extract_text())
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_correct_existing_text_saves_copy_and_rejects_ambiguous_matches(self):
        from veyl.merge_window import inspect_input
        from veyl.page_editor import save_added_text
        from veyl.pdf_correction import save_text_correction
        text_pdf = self.root / "original text.pdf"
        save_added_text(inspect_input(self.source), text_pdf, {
            3: [(0.1, 0.2, "Due 2025. Pay now.")],
            4: [(0.1, 0.2, "2025 and 2025")],
        })
        original_bytes = text_pdf.read_bytes()
        picked = inspect_input(text_pdf)
        output = self.root / "corrected.pdf"
        with self.assertRaisesRegex(ValueError, "exactly one"):
            save_text_correction(picked, output, 4, "2025", "2026")
        with self.assertRaisesRegex(ValueError, "wider"):
            save_text_correction(picked, output, 3, "2025", "20267")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            save_text_correction(picked, output, 1, "2025", "2026")
        self.assertFalse(output.exists())
        save_text_correction(picked, output, 3, "2025", "2026")
        with output.open("rb") as stream:
            pages = PdfReader(stream).pages
            self.assertEqual(pages[2].extract_text().strip(), "Due 2026. Pay now.")
            self.assertEqual(pages[3].extract_text().strip(), "2025 and 2025")
        self.assertEqual(text_pdf.read_bytes(), original_bytes)
        with self.assertRaisesRegex(ValueError, "overwriting"):
            save_text_correction(picked, output, 3, "2025", "2026")

    def advanced(self, text, request_user=lambda _: "y"):
        return run_pdf_command(text, self.context.execute, self.context, self.policy, self.root,
                               request_user=request_user)

    def test_batch_page_commands_validate_and_preserve_requested_order(self):
        self.context.remember(self.source)
        self.assertIn("Saved:", self.advanced("extract pages 4, 1 and 2-3"))
        self.assertEqual(self.pages("report_extracted.pdf"), [(n, 0) for n in (400, 100, 200, 300)])
        self.assertIn("Saved:", self.advanced("remove pages 1 and 3 from report.pdf"))
        self.assertEqual(self.pages("report_removed.pdf"), [(200, 0), (400, 0)])
        self.assertIn("Saved:", self.advanced("rotate all pages of report.pdf by 90 degrees"))
        self.assertEqual(self.pages("report_rotated.pdf"), [(n, 90) for n in (100, 200, 300, 400)])
        self.assertIn("exactly once", self.advanced("rearrange pages of report.pdf in order 1, 2"))
        self.assertIn("only once", self.advanced("extract pages 1, 1 from report.pdf"))
        self.assertIn("cancelled", self.advanced("rearrange pages of report.pdf in order 4, 3, 2, 1", lambda _: None))
        self.assertTrue((self.root / "report.pdf").read_bytes() == self.original)

    def test_merge_those_pdfs_confirms_order_and_rechecks_inputs(self):
        cover = self.root / "cover.pdf"
        cover.write_bytes(self.original)
        self.make_pdf(widths=(500,))
        self.context._remember_search([str(self.source), str(cover)])
        def stale(request):
            self.assertLess(request.plan.index("cover.pdf"), request.plan.index("report.pdf"))
            self.source.write_bytes(b"changed")
            return "y"
        self.assertIn("changed", self.advanced("merge those PDFs", stale))
        self.assertFalse((self.root / "cover_merged.pdf").exists())
        self.make_pdf(widths=(500,))
        self.context._remember_search([str(self.source), str(cover)])
        self.assertIn("Saved:", self.advanced("merge those PDFs"))
        self.assertEqual(self.pages("cover_merged.pdf"), [(n, 0) for n in (100, 200, 300, 400, 500)])
        self.assertIn("Saved:", self.advanced("merge report.pdf and cover.pdf save as reversed.pdf"))
        self.assertEqual(self.pages("reversed.pdf"), [(n, 0) for n in (500, 100, 200, 300, 400)])

    def test_lossless_compression_saves_only_a_smaller_verified_copy(self):
        from pypdf.generic import DecodedStreamObject, NameObject
        writer = PdfWriter()
        page = writer.add_blank_page(100, 200)
        stream = DecodedStreamObject()
        stream.set_data(b"q 1 0 0 1 0 0 cm Q\n" * 5000)
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.write(self.source)
        original_bytes = self.source.read_bytes()
        confirmations = []

        def approve(request):
            confirmations.append(request)
            return "y"

        self.assertIn("cancelled", self.advanced("compress report.pdf", lambda _: None))
        self.assertFalse((self.root / "report_compressed.pdf").exists())
        self.assertIn("Saved:", self.advanced("compress report.pdf", approve))
        compressed = self.root / "report_compressed.pdf"
        self.assertLess(compressed.stat().st_size, len(original_bytes))
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertIn("original_size", confirmations[0].plan)
        self.assertIn("compressed_size", confirmations[0].plan)
        with compressed.open("rb") as output:
            self.assertEqual(PdfReader(output).pages[0].get_contents().get_data(), stream.get_data())
        self.assertIn("did not make", self.advanced("compress report_compressed.pdf", approve))
        self.assertEqual(len(confirmations), 1)
        self.assertFalse((self.root / "report_compressed_compressed.pdf").exists())

    def test_replacement_keeps_verified_original_backup(self):
        from veyl.page_editor import save_page_order
        from veyl.pdf_merge import inspect_input
        original = self.source.read_bytes()
        item = inspect_input(self.source)
        save_page_order(item, self.source, list(range(item[2], 0, -1)), replace=True)
        backups = list(self.source.parent.glob("veyl-backup-*-"+self.source.name))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)

    def test_pdf_source_changed_during_approval(self):
        def change(*args, **kwargs):
            self.make_pdf(widths=(500, 600))
            return True
        self.confirm.side_effect = change
        result = self.command("remove page 1 from report.pdf")
        self.assertIn("Source changed", result)
        self.assertEqual(self.pages("report.pdf"), [(500, 0), (600, 0)])
        self.assertFalse((self.root / "report_removed.pdf").exists())

    def test_pdf_changed_during_save_choice(self):
        def choose(_):
            self.make_pdf(widths=(500, 600))
            return "replace"
        approval = Mock(return_value="replace_pdf")
        result = run_pdf_command("remove page 1 from report.pdf", self.context.execute,
                                 self.context, self.policy, self.root,
                                 choose_save=choose, request_user=approval)
        self.assertIn("changed", result)
        approval.assert_not_called()
        self.assertEqual(self.pages("report.pdf"), [(500, 0), (600, 0)])

    def test_pdf_replace_frontend_confirmation_and_context(self):
        self.context.remember(self.source)
        approve = Mock(return_value="replace_pdf")
        result = run_pdf_command("remove page 2 from report.pdf", self.context.execute,
                                 self.context, self.policy, self.root,
                                 choose_save=lambda _: "replace", request_user=approve)
        self.assertIn("Replaced:", result)
        approve.assert_called_once()
        self.assertEqual(approve.call_args.args[0].action, "replace_pdf")
        self.assertEqual(self.context.resolve(), self.source)
        self.assertEqual(self.context.handle("where is the output"), str(self.source))
        self.assertEqual(self.command("how many pages?"), "3 page(s).")
        self.assertEqual(len(list(self.root.glob("veyl-backup-*"))), 1)

    def test_blank_pdf_refuses_revoked_destination_before_publish(self):
        from veyl.pdf_tools import pdf_create
        target = self.root / "blank.pdf"
        blocked = self.policy.changed(target, "blocked")
        with patch("veyl.pdf_tools.AccessPolicy.load", side_effect=[self.policy, blocked]):
            with self.assertRaisesRegex(ValueError, "blocks"):
                pdf_create(str(target))
        self.assertFalse(target.exists())
